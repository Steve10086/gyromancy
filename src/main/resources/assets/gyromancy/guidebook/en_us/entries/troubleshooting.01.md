# Checklist for Silent Arrays

## Before You Redraw Everything

Nine times out of ten, when an array refuses to light, mana is not being stubborn. Something in your strokes is off.

When an array fails to resonate, standing within **16 meters** of it reveals the sign of what went wrong. Instead of staring blankly at dead ink, check these common culprits first:

<!-- page -->

## Common Failure Signs

- **No matching core operator**
  The circle lacks its required center rune, or a mandatory pair is missing its partner. Examples: drawing a Tornado without ${symbol.gyromancy.wind}, or drawing Crush with ${symbol.gyromancy.earth} while forgetting ${symbol.gyromancy.revert}.
- **Operator rejected this input combination**
  The main spell was recognized, but you slipped in an unwelcome rune. For instance, a Light Sword accepts only ${symbol.gyromancy.star} and ${symbol.gyromancy.motion}, Water Ball rejects ${symbol.gyromancy.split}, and Mana Projectile rejects ${symbol.gyromancy.revert} (mana has no inverse element).
- **Does not form a runnable spell**
  The drawing looks tidy enough, yet its outermost layer is only a standalone number or modifier with no actual spell attached.
- **Insufficient element**
  **The classic beginner trap.** Your ink color is right, yet your strokes are too thin or your runes too small to meet the casting threshold. Ordinary projectiles and fields require at least **20 ${unit.gyromancy.gyro}** of their primary element, while most modifiers require **10 ${unit.gyromancy.gyro}** of Mana. Widen your pen tip or draw the runes larger and try again.

<!-- page -->

## Nesting and Ring Traps

- **Mixing fields and projectiles**
  Never stuff a Shape modifier into a projectile, nor try to push a Wind Field with Momentum.
- **Misplaced indexed circles**
  Indexed circles (I, II, III) work only inside spells that declare ordered inputs; placing them in an ordinary array breaks compilation.
- **Wireless waiting or dependency cycles**
  Confirm that the publishing array is lit and running, that both ends share the exact same **set of Secret Texts**, and that two wireless arrays do not point in a loop at each other.

With a pair of **Element Resonance Glasses** from the workshop folio, you could spot stray strokes and ambient concentrations at a glance. Since the advanced mana materials for their lenses are so scarce, keep an eye on the signs of failed resonance and train your judgment the old-fashioned way.
