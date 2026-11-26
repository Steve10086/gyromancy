package com.astune.gyromancy.recipe;

import com.astune.gyromancy.registry.ModRecipes;
import com.mojang.serialization.Codec;
import com.mojang.serialization.MapCodec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.core.HolderLookup;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.core.registries.Registries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.crafting.Recipe;
import net.minecraft.world.item.crafting.RecipeInput;
import net.minecraft.world.item.crafting.RecipeSerializer;
import net.minecraft.world.item.crafting.RecipeType;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;

import java.util.Objects;
import java.util.Optional;
import java.util.Set;

/**
 * Data-driven block transformation recipe executed inside an earth aggregation field.
 *
 * <p>A position holding {@link #input()} can transform into {@link #output()} over
 * {@link #duration()} base ticks when the optional {@link #catalyst()} block is
 * present somewhere inside the same aggregation field.</p>
 */
public final class AggregationRecipe implements Recipe<AggregationRecipe.Input> {
    private final Block input;
    private final Optional<Block> catalyst;
    private final Block output;
    private final int duration;
    private final boolean chain;

    public AggregationRecipe(Block input, Optional<Block> catalyst, Block output, int duration) {
        this(input, catalyst, output, duration, true);
    }

    public AggregationRecipe(Block input, Optional<Block> catalyst, Block output, int duration, boolean chain) {
        this.input = Objects.requireNonNull(input, "input");
        this.catalyst = Objects.requireNonNull(catalyst, "catalyst");
        this.output = Objects.requireNonNull(output, "output");
        if (duration <= 0) {
            throw new IllegalArgumentException("Aggregation recipe duration must be positive");
        }
        this.duration = duration;
        this.chain = chain;
    }

    public Block input() {
        return input;
    }

    public Optional<Block> catalyst() {
        return catalyst;
    }

    public Block output() {
        return output;
    }

    public int duration() {
        return duration;
    }

    /** Whether presence of this recipe's catalyst implies its input block is also effectively present. */
    public boolean chain() {
        return chain;
    }

    /** Matches vanilla cave/void air whenever the recipe input is {@link Blocks#AIR}. */
    public boolean matchesBlock(BlockState state) {
        if (state == null) return false;
        return input == Blocks.AIR ? state.isAir() : state.is(input);
    }

    /** Returns true when no catalyst is required or the field currently contains it. */
    public boolean hasCatalyst(Set<Block> presentBlocks) {
        return catalyst.isEmpty() || (presentBlocks != null && presentBlocks.contains(catalyst.get()));
    }

    @Override
    public boolean matches(Input recipeInput, Level level) {
        return recipeInput != null
                && matchesBlock(recipeInput.targetState())
                && hasCatalyst(recipeInput.presentBlocks());
    }

    @Override
    public ItemStack assemble(Input recipeInput, HolderLookup.Provider registries) {
        return new ItemStack(output.asItem());
    }

    @Override
    public boolean canCraftInDimensions(int width, int height) {
        return true;
    }

    @Override
    public ItemStack getResultItem(HolderLookup.Provider registries) {
        return new ItemStack(output.asItem());
    }

    @Override
    public RecipeSerializer<?> getSerializer() {
        return ModRecipes.AGGREGATION_RECIPE.get();
    }

    @Override
    public RecipeType<?> getType() {
        return ModRecipes.AGGREGATION_TYPE.get();
    }

    /** RecipeInput adapter carrying the target block state and the set of blocks inside the field. */
    public record Input(BlockState targetState, Set<Block> presentBlocks) implements RecipeInput {
        @Override
        public ItemStack getItem(int index) {
            return ItemStack.EMPTY;
        }

        @Override
        public int size() {
            return 0;
        }

        @Override
        public boolean isEmpty() {
            return false;
        }
    }

    public static final class Serializer implements RecipeSerializer<AggregationRecipe> {
        private static final MapCodec<AggregationRecipe> CODEC = RecordCodecBuilder.mapCodec(instance ->
                instance.group(
                        BuiltInRegistries.BLOCK.byNameCodec().fieldOf("input")
                                .forGetter(AggregationRecipe::input),
                        BuiltInRegistries.BLOCK.byNameCodec().optionalFieldOf("catalyst")
                                .forGetter(AggregationRecipe::catalyst),
                        BuiltInRegistries.BLOCK.byNameCodec().fieldOf("output")
                                .forGetter(AggregationRecipe::output),
                        Codec.intRange(1, Integer.MAX_VALUE).fieldOf("duration")
                                .forGetter(AggregationRecipe::duration),
                        Codec.BOOL.optionalFieldOf("chain", true)
                                .forGetter(AggregationRecipe::chain)
                ).apply(instance, AggregationRecipe::new));

        private static final StreamCodec<RegistryFriendlyByteBuf, AggregationRecipe> STREAM_CODEC =
                StreamCodec.composite(
                        ByteBufCodecs.registry(Registries.BLOCK), AggregationRecipe::input,
                        ByteBufCodecs.optional(ByteBufCodecs.registry(Registries.BLOCK)), AggregationRecipe::catalyst,
                        ByteBufCodecs.registry(Registries.BLOCK), AggregationRecipe::output,
                        ByteBufCodecs.VAR_INT, AggregationRecipe::duration,
                        ByteBufCodecs.BOOL, AggregationRecipe::chain,
                        AggregationRecipe::new);

        @Override
        public MapCodec<AggregationRecipe> codec() {
            return CODEC;
        }

        @Override
        public StreamCodec<RegistryFriendlyByteBuf, AggregationRecipe> streamCodec() {
            return STREAM_CODEC;
        }
    }
}
