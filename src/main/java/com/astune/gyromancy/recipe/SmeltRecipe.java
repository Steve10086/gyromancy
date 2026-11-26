package com.astune.gyromancy.recipe;

import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.registry.ModRecipes;
import com.mojang.serialization.Codec;
import com.mojang.serialization.DataResult;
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

import java.util.List;
import java.util.Locale;
import java.util.Objects;
import java.util.Optional;
import java.util.function.ToDoubleFunction;

/**
 * Data-driven special smelting recipe executed by {@code SmeltOp} on items and blocks.
 *
 * <p>Each recipe consumes a single {@link Ingredient}, specifies a base
 * {@link #cookingTime()} in ticks (scaled by {@code SmeltOp}'s speed multiplier),
 * and may require zero or more {@link ElementRange} concentration constraints.</p>
 */
public final class SmeltRecipe implements Recipe<SmeltRecipe.Input> {
    private final Ingredient ingredient;
    private final ItemStack result;
    private final int cookingTime;
    private final List<ElementRange> elementRanges;

    public SmeltRecipe(Ingredient ingredient, ItemStack result, int cookingTime,
                       List<ElementRange> elementRanges) {
        this.ingredient = Objects.requireNonNull(ingredient, "ingredient");
        if (result == null || result.isEmpty()) {
            throw new IllegalArgumentException("Smelt recipe result must be non-empty");
        }
        if (cookingTime <= 0) {
            throw new IllegalArgumentException("Smelt recipe cooking_time must be positive");
        }
        this.result = result.copy();
        this.cookingTime = cookingTime;
        this.elementRanges = elementRanges == null ? List.of() : List.copyOf(elementRanges);
    }

    public Ingredient ingredient() {
        return ingredient;
    }

    public ItemStack result() {
        return result.copy();
    }

    public int cookingTime() {
        return cookingTime;
    }

    public List<ElementRange> elementRanges() {
        return elementRanges;
    }

    /** Returns true when all configured element concentration ranges are satisfied. */
    public boolean matchesElements(ToDoubleFunction<ElementType> elementLevels) {
        return ElementRange.matchesAll(elementRanges, elementLevels);
    }

    @Override
    public boolean matches(Input input, Level level) {
        return input != null
                && !input.isEmpty()
                && ingredient.test(input.item())
                && matchesElements(input.elementLevels());
    }

    @Override
    public ItemStack assemble(Input input, HolderLookup.Provider registries) {
        return result.copy();
    }

    @Override
    public boolean canCraftInDimensions(int width, int height) {
        return true;
    }

    @Override
    public ItemStack getResultItem(HolderLookup.Provider registries) {
        return result.copy();
    }

    @Override
    public RecipeSerializer<?> getSerializer() {
        return ModRecipes.SMELT_RECIPE.get();
    }

    @Override
    public RecipeType<?> getType() {
        return ModRecipes.SMELT_TYPE.get();
    }

    /** Inclusive concentration bound on one element: min-only, max-only, or [min, max]. */
    public record ElementRange(ElementType element, Optional<Double> min, Optional<Double> max) {
        public static final Codec<ElementType> ELEMENT_CODEC = Codec.STRING.comapFlatMap(
                ElementRange::parseElement,
                type -> type.name().toLowerCase(Locale.ROOT));

        public static final Codec<ElementRange> CODEC = RecordCodecBuilder.<ElementRange>create(instance ->
                instance.group(
                        ELEMENT_CODEC.fieldOf("element").forGetter(ElementRange::element),
                        Codec.DOUBLE.optionalFieldOf("min").forGetter(ElementRange::min),
                        Codec.DOUBLE.optionalFieldOf("max").forGetter(ElementRange::max)
                ).apply(instance, ElementRange::new)
        );

        public static boolean matchesAll(List<ElementRange> ranges,
                                         ToDoubleFunction<ElementType> elementLevels) {
            if (ranges == null || ranges.isEmpty()) return true;
            Objects.requireNonNull(elementLevels, "elementLevels");
            for (ElementRange range : ranges) {
                if (!range.matches(elementLevels.applyAsDouble(range.element()))) {
                    return false;
                }
            }
            return true;
        }

        public static final StreamCodec<RegistryFriendlyByteBuf, ElementRange> STREAM_CODEC =
                StreamCodec.composite(
                        ByteBufCodecs.VAR_INT.map(ElementType::byIndex, Enum::ordinal),
                        ElementRange::element,
                        ByteBufCodecs.optional(ByteBufCodecs.DOUBLE),
                        ElementRange::min,
                        ByteBufCodecs.optional(ByteBufCodecs.DOUBLE),
                        ElementRange::max,
                        ElementRange::new);

        public ElementRange {
            Objects.requireNonNull(element, "element");
            Objects.requireNonNull(min, "min");
            Objects.requireNonNull(max, "max");
            if (min.isEmpty() && max.isEmpty()) {
                throw new IllegalArgumentException("ElementRange must specify at least one of min or max");
            }
            if (min.isPresent() && !Double.isFinite(min.get())) {
                throw new IllegalArgumentException("ElementRange min must be finite");
            }
            if (max.isPresent() && !Double.isFinite(max.get())) {
                throw new IllegalArgumentException("ElementRange max must be finite");
            }
            if (min.isPresent() && max.isPresent() && min.get() > max.get()) {
                throw new IllegalArgumentException("ElementRange min cannot exceed max");
            }
        }

        public boolean matches(double value) {
            if (!Double.isFinite(value)) return false;
            if (min.isPresent() && value < min.get()) return false;
            if (max.isPresent() && value > max.get()) return false;
            return true;
        }

        private static DataResult<ElementType> parseElement(String raw) {
            if (raw == null || raw.isBlank()) {
                return DataResult.error(() -> "Element name cannot be blank");
            }
            try {
                return DataResult.success(ElementType.valueOf(raw.trim().toUpperCase(Locale.ROOT)));
            } catch (IllegalArgumentException exception) {
                return DataResult.error(() -> "Unknown element type: " + raw);
            }
        }

        private static DataResult<ElementRange> validate(ElementRange range) {
            return DataResult.success(range);
        }
    }

    /** RecipeInput carrying the candidate stack and a lazy element-level lookup. */
    public record Input(ItemStack item, ToDoubleFunction<ElementType> elementLevels) implements RecipeInput {
        @Override
        public ItemStack getItem(int index) {
            if (index != 0) throw new IllegalArgumentException("No item for index " + index);
            return item;
        }

        @Override
        public int size() {
            return 1;
        }

        @Override
        public boolean isEmpty() {
            return item == null || item.isEmpty();
        }
    }

    public static final class Serializer implements RecipeSerializer<SmeltRecipe> {
        private static final MapCodec<SmeltRecipe> CODEC = RecordCodecBuilder.mapCodec(instance ->
                instance.group(
                        Ingredient.CODEC_NONEMPTY.fieldOf("ingredient")
                                .forGetter(SmeltRecipe::ingredient),
                        ItemStack.STRICT_CODEC.fieldOf("result")
                                .forGetter(SmeltRecipe::result),
                        Codec.intRange(1, Integer.MAX_VALUE).fieldOf("cooking_time")
                                .forGetter(SmeltRecipe::cookingTime),
                        ElementRange.CODEC.listOf().optionalFieldOf("element_ranges", List.of())
                                .forGetter(SmeltRecipe::elementRanges)
                ).apply(instance, SmeltRecipe::new));

        private static final StreamCodec<RegistryFriendlyByteBuf, SmeltRecipe> STREAM_CODEC =
                StreamCodec.composite(
                        Ingredient.CONTENTS_STREAM_CODEC, SmeltRecipe::ingredient,
                        ItemStack.STREAM_CODEC, SmeltRecipe::result,
                        ByteBufCodecs.VAR_INT, SmeltRecipe::cookingTime,
                        ElementRange.STREAM_CODEC.apply(ByteBufCodecs.list()), SmeltRecipe::elementRanges,
                        SmeltRecipe::new);

        @Override
        public MapCodec<SmeltRecipe> codec() {
            return CODEC;
        }

        @Override
        public StreamCodec<RegistryFriendlyByteBuf, SmeltRecipe> streamCodec() {
            return STREAM_CODEC;
        }
    }
}
