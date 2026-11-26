# Continuous Spin

Triggered by ${symbol.gyromancy.loop}, continuously rotating a vector built from enclosed arrows around a chosen axis.

${symbol.gyromancy.arrow} (tangential) and ${symbol.gyromancy.arrow_up} (direct) form the vector to rotate, while nested raw groups and vector sub-structures sum to define the rotation axis. When the axis is zero, it defaults to the host's velocity, facing, or array normal.

Spin rate scales with the stroke length of ${symbol.gyromancy.loop}; ${symbol.gyromancy.revert} reverses the spin direction. Because this vector changes over time, it pairs naturally with dynamic Momentum acceleration. Cassius.
