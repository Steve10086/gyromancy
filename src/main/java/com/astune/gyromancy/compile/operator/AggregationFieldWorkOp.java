package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.field.CircularFieldShape;
import com.astune.gyromancy.api.field.MagicFieldShape;
import com.astune.gyromancy.api.field.RectangularFieldShape;
import com.astune.gyromancy.api.field.ShapeOrientation;
import com.astune.gyromancy.entity.field.AggregationFieldEntity;
import com.astune.gyromancy.recipe.AggregationRecipe;
import com.astune.gyromancy.registry.ModRecipes;
import com.mojang.serialization.Codec;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.RandomSource;
import net.minecraft.world.item.crafting.RecipeHolder;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;

/**
 * Per-tick payload for {@link AggregationFieldEntity}.
 *
 * <p>Every block position inside the field can transform concurrently using
 * data-driven {@link AggregationRecipe} definitions. When multiple recipes are
 * eligible for a position upon starting a task, one is chosen uniformly at
 * random. Conversion speed scales linearly from 0.5 at the shape boundary to
 * 1.5 at the centre, multiplied by {@code max(0.1, averageEarth / 1000)}.</p>
 */
public final class AggregationFieldWorkOp extends OnEntityTickOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "aggregation_field_work");
    public static final Codec<AggregationFieldWorkOp> CODEC = Codec.unit(AggregationFieldWorkOp::new);

    public static final double EDGE_EFFICIENCY = 0.5;
    public static final double CENTER_EFFICIENCY = 1.5;
    public static final double MIN_ELEMENT_MULTIPLIER = 0.1;
    public static final double EARTH_REFERENCE_CONCENTRATION = 1000.0;

    private record Task(AggregationRecipe recipe, double progress) {}

    private final Map<BlockPos, Task> tasks = new HashMap<>();

    @Override
    public ResourceLocation typeId() {
        return ID;
    }

    @Override
    protected Codec<AggregationFieldWorkOp> codec() {
        return CODEC;
    }

    @Override
    public void onEntityTick(EntityTickContext ctx) {
        if (ctx.isClientSide() || !(ctx.owner() instanceof AggregationFieldEntity field)) return;

        Level level = ctx.level();
        List<BlockPos> inside = field.listInside();
        if (inside.isEmpty()) {
            tasks.clear();
            return;
        }

        Set<BlockPos> insideSet = new HashSet<>(inside);
        Set<Block> actualPresentBlocks = new HashSet<>();
        for (BlockPos pos : inside) {
            actualPresentBlocks.add(level.getBlockState(pos).getBlock());
        }

        List<AggregationRecipe> allRecipes = level.getRecipeManager()
                .getAllRecipesFor(ModRecipes.AGGREGATION_TYPE.get())
                .stream()
                .map(RecipeHolder::value)
                .toList();
        if (allRecipes.isEmpty()) {
            tasks.clear();
            return;
        }

        Set<Block> effectivePresentBlocks = effectivePresentBlocks(actualPresentBlocks, allRecipes);

        tasks.entrySet().removeIf(entry -> {
            BlockPos pos = entry.getKey();
            if (!insideSet.contains(pos)) return true;
            AggregationRecipe recipe = entry.getValue().recipe();
            return !recipe.matchesBlock(level.getBlockState(pos))
                    || !recipe.hasCatalyst(effectivePresentBlocks);
        });

        double elementMultiplier = elementEfficiency(field.averageConcentration());
        RandomSource random = field.getRandom();

        for (BlockPos pos : inside) {
            BlockState state = level.getBlockState(pos);
            Task task = tasks.get(pos);
            if (task == null) {
                List<AggregationRecipe> eligible = eligibleRecipes(state, effectivePresentBlocks, allRecipes);
                if (eligible.isEmpty()) continue;
                AggregationRecipe chosen = pickRecipe(eligible, random);
                task = new Task(chosen, 0.0);
                tasks.put(pos, task);
            }

            double rate = positionEfficiency(field.shape(), field.shapeOrientation(), field.position(), pos)
                    * elementMultiplier;
            double nextProgress = task.progress() + rate;
            if (nextProgress >= task.recipe().duration()) {
                tasks.remove(pos);
                level.setBlock(pos, task.recipe().output().defaultBlockState(), Block.UPDATE_ALL);
            } else {
                tasks.put(pos, new Task(task.recipe(), nextProgress));
            }
        }
    }

    /** Linearly interpolates efficiency from 1.5 at the centre to 0.5 at the shape boundary. */
    public static double positionEfficiency(MagicFieldShape shape, ShapeOrientation orientation,
                                            Vec3 fieldCenter, BlockPos pos) {
        double normalizedDistance = normalizedDistance(shape, orientation, pos.getCenter().subtract(fieldCenter));
        double clamped = Math.clamp(normalizedDistance, 0.0, 1.0);
        return CENTER_EFFICIENCY - (CENTER_EFFICIENCY - EDGE_EFFICIENCY) * clamped;
    }

    /** Computes {@code max(0.1, ln(max(0, averageEarth) / 1000 + 1))}. */
    public static double elementEfficiency(double averageEarthConcentration) {
        if (!Double.isFinite(averageEarthConcentration)) return MIN_ELEMENT_MULTIPLIER;
        double clampedEarth = Math.max(0.0, averageEarthConcentration);
        return Math.max(MIN_ELEMENT_MULTIPLIER,
                Math.log(clampedEarth / EARTH_REFERENCE_CONCENTRATION + 1.0));
    }

    /** Collects all recipes whose input matches {@code state} and whose optional catalyst is present. */
    public static List<AggregationRecipe> eligibleRecipes(BlockState state, Set<Block> presentBlocks,
                                                          List<AggregationRecipe> recipes) {
        List<AggregationRecipe> eligible = new ArrayList<>();
        for (AggregationRecipe recipe : recipes) {
            if (recipe.matchesBlock(state) && recipe.hasCatalyst(presentBlocks)) {
                eligible.add(recipe);
            }
        }
        return eligible;
    }

    /** Picks one recipe uniformly at random from a non-empty eligible list. */
    public static AggregationRecipe pickRecipe(List<AggregationRecipe> eligible, RandomSource random) {
        if (eligible.size() == 1) return eligible.getFirst();
        return eligible.get(random.nextInt(eligible.size()));
    }

    /**
     * Expands the set of present blocks by repeatedly inferring the {@code input}
     * of any recipe with {@code chain == true} whose required {@code catalyst} is
     * already present (either physically or via prior chain inference).
     */
    public static Set<Block> effectivePresentBlocks(Set<Block> actualPresentBlocks,
                                                    List<AggregationRecipe> allRecipes) {
        List<ChainRule<Block>> rules = new ArrayList<>(allRecipes.size());
        for (AggregationRecipe recipe : allRecipes) {
            rules.add(new ChainRule<>(recipe.input(), recipe.catalyst(), recipe.chain()));
        }
        return expandChain(actualPresentBlocks, rules);
    }

    /** Pure generic fixpoint expansion for catalyst-to-input chain deduction. */
    public record ChainRule<T>(T input, Optional<T> catalyst, boolean chain) {}

    public static <T> Set<T> expandChain(Set<T> actualPresent, List<ChainRule<T>> rules) {
        Set<T> effective = new HashSet<>(actualPresent);
        boolean changed = true;
        while (changed) {
            changed = false;
            for (ChainRule<T> rule : rules) {
                if (!rule.chain() || rule.catalyst().isEmpty()) continue;
                if (effective.contains(rule.catalyst().get()) && effective.add(rule.input())) {
                    changed = true;
                }
            }
        }
        return effective;
    }

    /** Returns normalized distance in [0, +inf) where 0 is the centre and 1 is the boundary. */
    static double normalizedDistance(MagicFieldShape shape, ShapeOrientation orientation, Vec3 relativePoint) {
        Vec3 local = orientation.toLocalSpace(relativePoint);
        if (shape instanceof CircularFieldShape circle) {
            double rx = circle.width() * 0.5;
            double ry = circle.height() * 0.5;
            double rz = circle.length() * 0.5;
            return Math.sqrt(
                    square(local.x / rx)
                            + square(local.y / ry)
                            + square(local.z / rz));
        }
        if (shape instanceof RectangularFieldShape rect) {
            double rx = rect.width() * 0.5;
            double ry = rect.height() * 0.5;
            double rz = rect.length() * 0.5;
            return Math.max(Math.abs(local.x) / rx,
                    Math.max(Math.abs(local.y) / ry, Math.abs(local.z) / rz));
        }
        AABB bounds = shape.bounds(orientation);
        double rx = Math.max(1.0E-6, bounds.getXsize() * 0.5);
        double ry = Math.max(1.0E-6, bounds.getYsize() * 0.5);
        double rz = Math.max(1.0E-6, bounds.getZsize() * 0.5);
        return Math.max(Math.abs(relativePoint.x) / rx,
                Math.max(Math.abs(relativePoint.y) / ry, Math.abs(relativePoint.z) / rz));
    }

    private static double square(double v) {
        return v * v;
    }
}
