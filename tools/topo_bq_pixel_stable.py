"""Pixel overlap alignment with an explicit deterministic near-tie rule."""
import torch
import torch.nn.functional as F
import topo_bq_quadrant_pixel_overlap as pixel
import topo_bq_tran_reconstruct as rec

TIE_EPS=1e-6


def stable_choice(dice):
    """Choose the first view within 1e-6 of the best overlap."""
    best=dice.max(dim=1,keepdim=True).values
    return (dice>=best-TIE_EPS).to(torch.int64).argmax(dim=1)


class StablePixelOverlapWarp(pixel.PixelOverlapWarp):
    @torch.no_grad()
    def align(self,q,qtokens,ids):
        b,k=ids.shape;n=b*k
        if len(q)!=b or len(qtokens)!=b or self.template_tokens.numel()==0:raise ValueError('cache or batch mismatch')
        with torch.autocast(device_type=q.device.type,enabled=False):
            tokens=self.template_tokens[ids].reshape(n*4,16,128)
            expanded=qtokens[:,None,None].expand(b,k,4,16,128).reshape(n*4,16,128)
            attention,_=self.field.field_cross(expanded,tokens,tokens,need_weights=False)
            hidden=self.field.field_head[1](self.field.field_head[0](torch.cat((expanded,attention),dim=-1).flatten(1)))
            params=self.field.field_head[2](hidden)
            unit=rec.base.unit_grid(32,32,1,q.device)
            rotations=torch.stack([torch.rot90(unit,-angle,(1,2))[0] for angle in range(4)])
            grid=rec.field.field_points(params,rotations.repeat(n,1,1,1))
            source=q.float().repeat_interleave(k*4,dim=0)
            warped=F.grid_sample(source,grid,mode='bilinear',padding_mode='zeros',align_corners=False)
            targets=self.template_masks[ids.flatten()].repeat_interleave(4,dim=0)
            dice=rec.reconstruction_scores(warped,targets)[0].reshape(n,4)
            selected=stable_choice(dice)
            output=warped.reshape(n,4,1,32,32)[torch.arange(n,device=q.device),selected]
        return output,selected.reshape(b,k)


def use_stable(model):
    model.aligner.__class__=StablePixelOverlapWarp
    return model
