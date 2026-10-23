package com.astune.gyromancy.item;

import com.astune.gyromancy.Gyromancy;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.item.ArmorItem;
import net.minecraft.world.item.ArmorMaterial;
import net.minecraft.world.item.ArmorMaterials;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.TooltipFlag;
import net.minecraft.world.item.component.ItemAttributeModifiers;

import java.util.List;

/** Helmet-slot equipment enabling rune syntax hints. */
public final class ElementResonanceGlassesItem extends ArmorItem {
    private static final ResourceLocation ARMOR_TEXTURE =
            ResourceLocation.fromNamespaceAndPath(
                    Gyromancy.MODID,
                    "textures/models/armor/element_resonance_glasses_layer_1.png");

    public ElementResonanceGlassesItem() {
        super(ArmorMaterials.LEATHER, ArmorItem.Type.HELMET,
                new net.minecraft.world.item.Item.Properties()
                        .stacksTo(1)
                        .durability(ArmorItem.Type.HELMET.getDurability(15)));
    }

    @Override
    public int getDefense() {
        return 0;
    }

    @Override
    public ItemAttributeModifiers getDefaultAttributeModifiers() {
        return ItemAttributeModifiers.EMPTY;
    }

    @Override
    public ResourceLocation getArmorTexture(ItemStack stack, Entity entity,
                                            EquipmentSlot slot,
                                            ArmorMaterial.Layer layer,
                                            boolean innerModel) {
        return ARMOR_TEXTURE;
    }

    @Override
    public void appendHoverText(ItemStack stack, TooltipContext context,
                                List<Component> tooltip, TooltipFlag flag) {
        super.appendHoverText(stack, context, tooltip, flag);
        tooltip.add(Component.translatable(
                "item.gyromancy.element_resonance_glasses.help"));
    }
}
