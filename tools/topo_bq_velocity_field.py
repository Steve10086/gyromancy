"""Padded 2D stationary velocity field for the BQ liquid experiment."""

import torch
import torch.nn.functional as F

from topo_bq_tran import unit_grid


CONTROL_SIDE = 8
FLOW_SIDE = 48
DOMAIN = 1.5
SQUARINGS = 5
VELOCITY_LIMIT = 0.7
PARAMETERS = 2 + 2 * CONTROL_SIDE**2
SIMILARITY_PARAMETERS = PARAMETERS + 3
MIN_DET = 0.05


def rotate(points, direction):
    c, s = F.normalize(direction.float(), dim=1).unbind(1)
    c, s = c[:, None, None], s[:, None, None]
    x, y = points.unbind(-1)
    return torch.stack((c * x - s * y, s * x + c * y), -1)


def sample(displacement, points):
    """Sample displacements, with identity continuation outside the lattice."""
    return F.grid_sample(displacement, points / DOMAIN, padding_mode='border',
                         align_corners=False).movedim(1, -1)


def integrate(controls, inverse=False, *, control_side=CONTROL_SIDE):
    batch = len(controls)
    grid = unit_grid(FLOW_SIDE, FLOW_SIDE, batch, controls.device) * DOMAIN
    outer_center = DOMAIN * (1 - 1 / FLOW_SIDE)
    # Keep the boundary fixed. Inside [-1,1] the taper has no effect.
    taper = ((outer_center - grid[:1].abs()) / (outer_center - 1)).clamp(0, 1).prod(-1)
    taper = taper.masked_fill(grid[:1].abs().amax(-1) >= outer_center - 1e-6, 0.0)
    velocity = VELOCITY_LIMIT * controls.float().tanh().reshape(batch, 2, control_side, control_side)
    velocity = F.grid_sample(velocity, grid, padding_mode='border', align_corners=False)
    sign = -1 if inverse else 1
    delta = velocity * (sign / 2**SQUARINGS) * taper[:, None]
    for _ in range(SQUARINGS):
        composed = sample(delta, grid + delta.movedim(1, -1)).movedim(-1, 1)
        # Only the outer row and column need to be exactly zero after composition.
        delta = (delta + composed).masked_fill(taper[:, None] == 0, 0)
    return delta, grid


def similarity(params):
    direction = params[:, :2]
    if params.shape[1] == PARAMETERS:
        scale = torch.ones_like(params[:, :1])
        translation = torch.zeros_like(params[:, :2])
    else:
        scale = params[:, PARAMETERS:PARAMETERS + 1].float().tanh().exp()
        translation = params[:, PARAMETERS + 1:].float().tanh()
    return direction, scale[:, None, None], translation[:, None, None]


def similarity_map(params, points, inverse=False):
    direction, scale, translation = similarity(params)
    if inverse:
        return rotate((points - translation) / scale, direction * direction.new_tensor((1, -1)))
    return rotate(points, direction) * scale + translation


def point_map(params, points, displacement, inverse=False):
    direction, scale, translation = similarity(params)
    if inverse:
        aligned = rotate((points - translation) / scale, direction * direction.new_tensor((1, -1)))
        return aligned + sample(displacement, aligned)
    return rotate(points + sample(displacement, points), direction) * scale + translation


def cell_determinants(grid):
    """Check all four corners of every bilinearly interpolated cell.

    The determinant is affine inside each cell, so checking four corners
    covers the cell. Together with a fixed outer boundary this guards the
    entire padded map, rather than just a few output pixel centers.
    """
    top = grid[:, :-1, 1:] - grid[:, :-1, :-1]
    bottom = grid[:, 1:, 1:] - grid[:, 1:, :-1]
    left = grid[:, 1:, :-1] - grid[:, :-1, :-1]
    right = grid[:, 1:, 1:] - grid[:, :-1, 1:]

    def cross(x, y):
        return x[..., 0] * y[..., 1] - x[..., 1] * y[..., 0]

    corners = torch.stack((cross(top, left), cross(top, right), cross(bottom, left), cross(bottom, right)))
    return corners / (2 * DOMAIN / FLOW_SIDE)**2


def minimum_determinant(grid):
    return cell_determinants(grid).amin(dim=(0, 2, 3))


def checked_grid(params, points):
    delta, lattice = integrate(params[:, 2:PARAMETERS])
    minimum = minimum_determinant(lattice + delta.movedim(1, -1))
    direction_valid = torch.isfinite(params[:, :2]).all(1) & (params[:, :2].norm(dim=1) > 1e-6)
    valid = (minimum >= MIN_DET) & direction_valid & torch.isfinite(params).all(1)
    mod = torch.where(valid[:, None, None, None], delta, 0.0)
    direction = torch.where(direction_valid[:, None], params[:, :2], params.new_tensor((1, 0)))
    globals_only = torch.where(torch.isfinite(params[:, PARAMETERS:]), params[:, PARAMETERS:], 0.0)
    safe_params = torch.cat((direction, params.new_zeros((len(params), PARAMETERS - 2)), globals_only), dim=1)
    return point_map(safe_params, points, mod), minimum, valid
