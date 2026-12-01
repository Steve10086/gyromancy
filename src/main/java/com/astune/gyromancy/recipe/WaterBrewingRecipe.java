package com.astune.gyromancy.recipe;

import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.registry.ModRecipes;
import com.mojang.serialization.Codec;
import com.mojang.serialization.MapCodec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.core.HolderLookup;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.crafting.Ingredient;
import net.minecraft.world.item.crafting.Recipe;
import net.minecraft.world.item.crafting.RecipeInput;
import net.minecraft.world.item.crafting.RecipeSerializer;
import net.minecraft.world.item.crafting.RecipeType;
import net.minecraft.world.level.Level;

import java.util.ArrayList;
import java.util.List;
import java.util.Objects;
import java.util.Optional;
import java.util.function.BiPredicate;
import java.util.function.ToDoubleFunction;

/**
 * Data-driven multi-ingredient, multi-output water ball brewing recipe with
 * optional element concentration constraints.
 */
public final class WaterBrewingRecipe implements Recipe<WaterBrewingRecipe.Input> {
    public static final int DEFAULT_BREWING_TIME = 400;

    private final List<Ingredient> ingredients;
    private final List<ItemStack> results;
    private final int brewingTime;
    private final List<SmeltRecipe.ElementRange> elementRanges;
    private final Optional<Ingredient> requiredPotionState;
    private final boolean consumePotionState;

    public WaterBrewingRecipe(List<Ingredient> ingredients, List<ItemStack> results,
                              int brewingTime, List<SmeltRecipe.ElementRange> elementRanges) {
        this(ingredients, results, brewingTime, elementRanges, Optional.empty(), false);
    }

    public WaterBrewingRecipe(List<Ingredient> ingredients, List<ItemStack> results,
                              int brewingTime, List<SmeltRecipe.ElementRange> elementRanges,
                              Optional<Ingredient> requiredPotionState, boolean consumePotionState) {
        if (ingredients == null || ingredients.isEmpty()) {
            throw new IllegalArgumentException("Water brewing recipe requires at least one ingredient");
        }
        if (results == null || results.isEmpty()
                || results.stream().anyMatch(stack -> stack == null || stack.isEmpty())) {
            throw new IllegalArgumentException("Water brewing recipe requires at least one non-empty result");
        }
        if (brewingTime <= 0) {
            throw new IllegalArgumentException("Water brewing recipe brewing_time must be positive");
        }
        this.ingredients = List.copyOf(ingredients);
        this.results = results.stream().map(ItemStack::copy).toList();
        this.brewingTime = brewingTime;
        this.elementRanges = elementRanges == null ? List.of() : List.copyOf(elementRanges);
        this.requiredPotionState = requiredPotionState == null ? Optional.empty() : requiredPotionState;
        this.consumePotionState = consumePotionState;
    }

    public List<Ingredient> ingredients() {
        return ingredients;
    }

    public List<ItemStack> results() {
        return results.stream().map(ItemStack::copy).toList();
    }

    public int brewingTime() {
        return brewingTime;
    }

    public List<SmeltRecipe.ElementRange> elementRanges() {
        return elementRanges;
    }

    public Optional<Ingredient> requiredPotionState() {
        return requiredPotionState;
    }

    public boolean consumePotionState() {
        return consumePotionState;
    }

    public boolean matchesPotionState(ItemStack currentPotionState) {
        if (requiredPotionState.isEmpty()) return true;
        if (currentPotionState == null || currentPotionState.isEmpty()) return false;
        return requiredPotionState.get().test(currentPotionState);
    }

    public boolean matchesElements(ToDoubleFunction<ElementType> elementLevels) {
        return SmeltRecipe.ElementRange.matchesAll(elementRanges, elementLevels);
    }

    /**
     * Finds a valid 1-to-1 assignment from each required ingredient to an
     * available item index, respecting each stack's available count.
     */
    public Optional<int[]> matchSlots(List<ItemStack> availableStacks) {
        int[] counts = new int[availableStacks.size()];
        for (int i = 0; i < availableStacks.size(); i++) {
            ItemStack stack = availableStacks.get(i);
            counts[i] = (stack == null || stack.isEmpty()) ? 0 : stack.getCount();
        }
        return Matcher.assignIngredients(ingredients, availableStacks, counts, Ingredient::test);
    }

    @Override
    public boolean matches(Input input, Level level) {
        if (input == null || input.isEmpty()) return false;
        if (!matchesElements(input.elementLevels())) return false;
        if (!matchesPotionState(input.potionState())) return false;
        return matchSlots(input.items()).isPresent();
    }

    @Override
    public ItemStack assemble(Input input, HolderLookup.Provider registries) {
        return results.getFirst().copy();
    }

    @Override
    public boolean canCraftInDimensions(int width, int height) {
        return true;
    }

    @Override
    public ItemStack getResultItem(HolderLookup.Provider registries) {
        return results.getFirst().copy();
    }

    @Override
    public RecipeSerializer<?> getSerializer() {
        return ModRecipes.WATER_BREWING_RECIPE.get();
    }

    @Override
    public RecipeType<?> getType() {
        return ModRecipes.WATER_BREWING_TYPE.get();
    }

    /** Pure generic backtracking matcher decoupled from Minecraft registries for unit testing. */
    public static final class Matcher {
        private Matcher() {}

        public static <I, S> Optional<int[]> assignIngredients(
                List<I> required,
                List<S> available,
                int[] remainingCounts,
                BiPredicate<I, S> predicate) {
            if (required.isEmpty()) return Optional.of(new int[0]);
            int[] assignment = new int[required.size()];
            int[] counts = remainingCounts.clone();
            return backtrack(0, required, available, counts, predicate, assignment)
                    ? Optional.of(assignment)
                    : Optional.empty();
        }

        private static <I, S> boolean backtrack(
                int index,
                List<I> required,
                List<S> available,
                int[] counts,
                BiPredicate<I, S> predicate,
                int[] assignment) {
            if (index == required.size()) return true;
            I ingredient = required.get(index);
            for (int slot = 0; slot < available.size(); slot++) {
                if (counts[slot] <= 0) continue;
                if (!predicate.test(ingredient, available.get(slot))) continue;
                counts[slot]--;
                assignment[index] = slot;
                if (backtrack(index + 1, required, available, counts, predicate, assignment)) {
                    return true;
                }
                counts[slot]++;
            }
            return false;
        }
    }

    public record Input(List<ItemStack> items, ToDoubleFunction<ElementType> elementLevels,
                        ItemStack potionState) implements RecipeInput {
        public Input(List<ItemStack> items, ToDoubleFunction<ElementType> elementLevels) {
            this(items, elementLevels, ItemStack.EMPTY);
        }

        @Override
        public ItemStack getItem(int index) {
            return items.get(index);
        }

        @Override
        public int size() {
            return items.size();
        }

        @Override
        public boolean isEmpty() {
            return items == null || items.isEmpty();
        }
    }

    public static final class Serializer implements RecipeSerializer<WaterBrewingRecipe> {
        private static final MapCodec<WaterBrewingRecipe> CODEC = RecordCodecBuilder.mapCodec(instance ->
                instance.group(
                        Ingredient.CODEC_NONEMPTY.listOf().fieldOf("ingredients")
                                .forGetter(WaterBrewingRecipe::ingredients),
                        ItemStack.STRICT_CODEC.listOf().fieldOf("results")
                                .forGetter(WaterBrewingRecipe::results),
                        Codec.intRange(1, Integer.MAX_VALUE).optionalFieldOf("brewing_time", DEFAULT_BREWING_TIME)
                                .forGetter(WaterBrewingRecipe::brewingTime),
                        SmeltRecipe.ElementRange.CODEC.listOf().optionalFieldOf("element_ranges", List.of())
                                .forGetter(WaterBrewingRecipe::elementRanges),
                        Ingredient.CODEC_NONEMPTY.optionalFieldOf("required_potion_state")
                                .forGetter(WaterBrewingRecipe::requiredPotionState),
                        Codec.BOOL.optionalFieldOf("consume_potion_state", false)
                                .forGetter(WaterBrewingRecipe::consumePotionState)
                ).apply(instance, WaterBrewingRecipe::new));

        private static final StreamCodec<RegistryFriendlyByteBuf, WaterBrewingRecipe> STREAM_CODEC =
                StreamCodec.composite(
                        Ingredient.CONTENTS_STREAM_CODEC.apply(ByteBufCodecs.list()), WaterBrewingRecipe::ingredients,
                        ItemStack.STREAM_CODEC.apply(ByteBufCodecs.list()), WaterBrewingRecipe::results,
                        ByteBufCodecs.VAR_INT, WaterBrewingRecipe::brewingTime,
                        SmeltRecipe.ElementRange.STREAM_CODEC.apply(ByteBufCodecs.list()), WaterBrewingRecipe::elementRanges,
                        ByteBufCodecs.optional(Ingredient.CONTENTS_STREAM_CODEC), WaterBrewingRecipe::requiredPotionState,
                        ByteBufCodecs.BOOL, WaterBrewingRecipe::consumePotionState,
                        WaterBrewingRecipe::new);

        @Override
        public MapCodec<WaterBrewingRecipe> codec() {
            return CODEC;
        }

        @Override
        public StreamCodec<RegistryFriendlyByteBuf, WaterBrewingRecipe> streamCodec() {
            return STREAM_CODEC;
        }
    }
}
