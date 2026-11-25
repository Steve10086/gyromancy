"""Use spatial stroke correspondences to refine a coarse BQ warp."""

import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_tran_reconstruct as rec
import topo_bq_velocity_field as velocity


RADIUS = 2
DESCRIPTOR_WIDTH = 16
SIDE = 32
MAX_VELOCITY = 0.5


class LocalRefiner(nn.Module):
    def __init__(self, coarse):
        super().__init__()
        self.coarse = coarse.requires_grad_(False).eval()
        self.descriptor = nn.Sequential(
            nn.Conv2d(1, DESCRIPTOR_WIDTH, 3, stride=2, padding=1),
            nn.GroupNorm(4, DESCRIPTOR_WIDTH), nn.SiLU(),
            nn.Conv2d(DESCRIPTOR_WIDTH, DESCRIPTOR_WIDTH, 3, padding=1),
        )
        patch = 2 * RADIUS + 1
        self.readout = nn.Sequential(
            nn.Conv2d(2 * DESCRIPTOR_WIDTH + patch**2 + 2, 32, 3, stride=2, padding=1),
            nn.GroupNorm(8, 32), nn.SiLU(),
            nn.Conv2d(32, 32, 3, padding=1), nn.GroupNorm(8, 32), nn.SiLU(),
            nn.Conv2d(32, 2, 3, padding=1),
        )
        nn.init.zeros_(self.readout[-1].weight)
        nn.init.zeros_(self.readout[-1].bias)

    def train(self, mode=True):
        super().train(mode)
        self.coarse.eval()
        return self

    def controls(self, aligned, template, template_features=None):
        query_features = self.descriptor(aligned)
        if template_features is None:
            template_features = self.descriptor(template)
        query_unit = F.normalize(query_features, dim=1, eps=1e-4)
        template_unit = F.normalize(template_features, dim=1, eps=1e-4)
        patch = 2 * RADIUS + 1
        batch, channels, height, width = query_unit.shape
        neighbors = F.unfold(query_unit, kernel_size=patch, padding=RADIUS)
        neighbors = neighbors.reshape(batch, channels, patch**2, height, width)
        correlation = (neighbors * template_unit[:, :, None]).sum(1)
        masks = F.avg_pool2d(torch.cat((aligned, template), dim=1), 2)
        return self.readout(torch.cat((query_features, template_features, correlation, masks), dim=1)).float().flatten(1)

    def refine(self, query, template, coarse_params, coarse_output, rotation=None, template_features=None):
        controls = self.controls(coarse_output, template, template_features)
        # The integrator's input tanh is applied after this smooth rescaling.
        fraction = (MAX_VELOCITY / velocity.VELOCITY_LIMIT) * controls.tanh()
        bounded = fraction.atanh()
        direct, lattice = velocity.integrate(bounded)
        minimum = velocity.minimum_determinant(lattice + direct.movedim(1, -1))
        valid = minimum >= velocity.MIN_DET
        if not self.training:
            direct = torch.where(valid[:, None, None, None], direct, 0)
        points = rec.base.unit_grid(SIDE, SIDE, len(query), query.device)
        shifted = points + velocity.sample(direct, points)
        if rotation is not None:
            shifted = velocity.rotate(shifted, rotation)
        forward = rec.field.field_points(coarse_params, shifted)
        output = F.grid_sample(query, forward, align_corners=False)
        return output, forward, bounded, minimum, valid

    def forward(self, query, template):
        with torch.no_grad():
            coarse_params = self.coarse.field_parameters(query, template).float()
            points = rec.base.unit_grid(SIDE, SIDE, len(query), query.device)
            grid = rec.field.field_points(coarse_params, points)
            coarse_output = F.grid_sample(query, grid, align_corners=False)
        output, grid, controls, minimum, valid = self.refine(query, template, coarse_params, coarse_output)
        return output, grid, coarse_params, controls, minimum, valid


class RefinedWarp(pixel.PixelOverlapWarp):
    def __init__(self, refiner):
        super().__init__()
        self.field = refiner.coarse
        self.refiner = refiner
        self.register_buffer('canonical_descriptors', torch.empty(0), persistent=False)

    @torch.no_grad()
    def cache_templates(self, templates):
        super().cache_templates(templates)
        self.canonical_descriptors = self.refiner.descriptor(templates.float())

    def finish_views(self, q, ids, params, warped, targets, selected):
        index = torch.arange(len(selected), device=q.device) * 4 + selected
        # Existing four-view code rotates output positions clockwise as view increases.
        directions = q.new_tensor(((1, 0), (0, -1), (-1, 0), (0, 1)))
        query = q.repeat_interleave(ids.shape[1], dim=0)
        features = self.canonical_descriptors[ids].flatten(0, 1)
        return self.refiner.refine(query, targets[index], params[index], warped[index],
                                   directions[selected], features)[0]

