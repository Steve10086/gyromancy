package com.astune.gyromancy.registry;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.recipe.AggregationRecipe;
import com.astune.gyromancy.recipe.CanvasCopyRecipe;
import com.astune.gyromancy.recipe.CanvasUpgradeRecipe;
import com.astune.gyromancy.recipe.CrushRecipe;
import com.astune.gyromancy.recipe.InkMixingRecipe;
import com.astune.gyromancy.recipe.MortarGrindingRecipe;
import com.astune.gyromancy.recipe.SmeltRecipe;
import com.astune.gyromancy.recipe.WaterBrewingRecipe;
import net.minecraft.core.registries.Registries;
import net.minecraft.world.item.crafting.RecipeSerializer;
import net.minecraft.world.item.crafting.RecipeType;
import net.minecraft.world.item.crafting.SimpleCraftingRecipeSerializer;
import net.neoforged.neoforge.registries.DeferredRegister;

import java.util.function.Supplier;

/** Recipe types and serializers registered by Gyromancy. */
public final class ModRecipes {
    private ModRecipes() {}

    public static final DeferredRegister<RecipeSerializer<?>> RECIPE_SERIALIZERS =
            DeferredRegister.create(Registries.RECIPE_SERIALIZER, Gyromancy.MODID);

    public static final DeferredRegister<RecipeType<?>> RECIPE_TYPES =
            DeferredRegister.create(Registries.RECIPE_TYPE, Gyromancy.MODID);

    public static final Supplier<RecipeType<CrushRecipe>> CRUSH_TYPE =
            RECIPE_TYPES.register("crush", () -> new RecipeType<>() {});

    public static final Supplier<RecipeSerializer<CrushRecipe>> CRUSH_RECIPE =
            RECIPE_SERIALIZERS.register("crush", CrushRecipe.Serializer::new);

    public static final Supplier<RecipeType<AggregationRecipe>> AGGREGATION_TYPE =
            RECIPE_TYPES.register("aggregation", () -> new RecipeType<>() {});

    public static final Supplier<RecipeSerializer<AggregationRecipe>> AGGREGATION_RECIPE =
            RECIPE_SERIALIZERS.register("aggregation", AggregationRecipe.Serializer::new);

    public static final Supplier<RecipeType<SmeltRecipe>> SMELT_TYPE =
            RECIPE_TYPES.register("smelt", () -> new RecipeType<>() {});

    public static final Supplier<RecipeSerializer<SmeltRecipe>> SMELT_RECIPE =
            RECIPE_SERIALIZERS.register("smelt", SmeltRecipe.Serializer::new);

    public static final Supplier<RecipeType<WaterBrewingRecipe>> WATER_BREWING_TYPE =
            RECIPE_TYPES.register("water_brewing", () -> new RecipeType<>() {});

    public static final Supplier<RecipeSerializer<WaterBrewingRecipe>> WATER_BREWING_RECIPE =
            RECIPE_SERIALIZERS.register("water_brewing", WaterBrewingRecipe.Serializer::new);

    public static final Supplier<RecipeSerializer<CanvasUpgradeRecipe>> CANVAS_UPGRADE =
            RECIPE_SERIALIZERS.register("canvas_upgrade",
                    () -> new SimpleCraftingRecipeSerializer<>(CanvasUpgradeRecipe::new));

    public static final Supplier<RecipeSerializer<CanvasCopyRecipe>> CANVAS_COPY =
            RECIPE_SERIALIZERS.register("canvas_copy",
                    () -> new SimpleCraftingRecipeSerializer<>(CanvasCopyRecipe::new));

    public static final Supplier<RecipeSerializer<MortarGrindingRecipe>> MORTAR_GRINDING =
            RECIPE_SERIALIZERS.register("mortar_grinding",
                    MortarGrindingRecipe.Serializer::new);

    public static final Supplier<RecipeSerializer<InkMixingRecipe>> INK_MIXING =
            RECIPE_SERIALIZERS.register("ink_mixing",
                    InkMixingRecipe.Serializer::new);
}
