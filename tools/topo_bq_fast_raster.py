#!/usr/bin/env python3
"""Fast implementation of the existing post-training distance rasterizer."""
import ctypes

import numpy as np

from topo_synthetic_generator import fit_paths
from topo_vector_raster import connected_components, border_pixels, crop_foreground
from topo_vector_template import _stroke_margin, stroke_pixel_width
import topo_round7_angle360_corpus as post

LIB=post.ROOT/'build/topo_vector_calibration_round11/bq_fast_raster/raster.dll'
_function=None


def fitted_mask(fitted, resolution, width):
    """Rasterize fitted pixel coordinates before cropping the foreground."""
    segments=np.ascontiguousarray([(*a,*b) for stroke in fitted for a,b in zip(stroke,stroke[1:])],dtype=np.float64)
    return fitted_mask_segments(segments, resolution, width)


def fitted_mask_segments(segments, resolution, width):
    """Rasterize an array of fitted line segments shaped [N, 4]."""
    global _function
    if _function is None:
        if not LIB.exists():
            return None
        library=ctypes.CDLL(str(LIB));_function=library.bq_raster
        _function.argtypes=[ctypes.POINTER(ctypes.c_double),ctypes.c_int,ctypes.c_int,
            ctypes.c_double,ctypes.POINTER(ctypes.c_uint8)]
        _function.restype=None
    segments=np.ascontiguousarray(segments,dtype=np.float64).reshape(-1,4)
    if not len(segments):raise ValueError('empty path')
    mask=np.empty((resolution,resolution),dtype=np.uint8)
    _function(segments.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),len(segments),resolution,width,
        mask.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)))
    return mask


def render(paths,angle,resolution,stroke_width_32):
    width=stroke_pixel_width(stroke_width_32,resolution)
    fitted=fit_paths(paths,angle,resolution,_stroke_margin(width))
    mask=fitted_mask(fitted,resolution,width)
    if mask is None:
        return post.fast_render(paths,angle,resolution,stroke_width_32)
    return crop_foreground(mask),{'connected':connected_components(mask)==1,'border_pixels':border_pixels(mask)}
