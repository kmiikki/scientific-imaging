#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations
from dataclasses import dataclass
from typing import Callable, Iterable, Optional, Tuple, List
import numpy as np
from numpy.typing import NDArray


Array = NDArray[np.floating]


# ----------------------------
# Parameters
# ----------------------------

@dataclass
class SRParams:
    """General super-resolution/TV pipeline parameters."""
    scale: int = 2                      # upscale factor f
    lambda_tv: float = 0.02             # TV regularization
    alpha_wiener: float = 1e-3          # Wiener constant (spectral protection)
    max_iter: int = 50                  # maximum TV optimization iterations
    eps_rel: float = 1e-3               # relative stopping criterion
    eps_abs: float = 1e-4               # absolute stopping criterion
    tv_isotropic: bool = True           # True: isotropic TV, False: anisotropic
    mu: float = 0.2                     # ADMM/Split-Bregman penalty parameter
    cg_tol: float = 1e-4                # CG tolerance for the J step
    cg_maxit: int = 100                 # maximum CG iterations
    boundary: str = "circular"          # "circular" | "reflect"
    remove_dc: bool = False             # remove DC before output
    output_bitdepth: Optional[int] = None  # None | 8 | 16
    prefilter: bool = True              # prefilter before downsampling
    robust_clip: Tuple[float, float] = (0.005, 0.995)  # robust scaling percentiles


# ----------------------------
# Color/grayscale I/O helpers
# ----------------------------

def _to_float01(img: NDArray) -> Array:
    """Convert uint8/uint16/float to float32 [0,1]."""
    if img.dtype == np.uint8:
        return img.astype(np.float32) / 255.0
    if img.dtype == np.uint16:
        return img.astype(np.float32) / 65535.0
    arr = img.astype(np.float32)
    # normalize values outside [0,1]
    if arr.max() > 1.0 + 1e-6:
        arr = (arr - arr.min()) / max(np.ptp(arr), 1e-12)
    return arr


def _from_float01(arr: Array, bitdepth: Optional[int]) -> NDArray:
    """Scale to the requested bit depth (or retain float)."""
    arr = np.clip(arr, 0.0, 1.0)
    if bitdepth == 8:
        return (arr * 255.0 + 0.5).astype(np.uint8)
    if bitdepth == 16:
        return (arr * 65535.0 + 0.5).astype(np.uint16)
    return arr


def _split_channels(img: Array) -> List[Array]:
    if img.ndim == 2:
        return [img]
    assert img.ndim == 3 and img.shape[2] in (3, 4), "Only gray/RGB/RGBA supported"
    return [img[..., c] for c in range(3)]  # ignore alpha if present


def _merge_channels(chs: List[Array]) -> Array:
    return chs[0] if len(chs) == 1 else np.stack(chs, axis=-1)


# ----------------------------
# Kernels and convolution
# ----------------------------

def build_box_kernel(f: int) -> Array:
    """An f×f box on the HR grid (pixel response), with sum 1."""
    k = np.ones((f, f), np.float32)
    k /= k.sum()
    return k


def build_motion_kernel_from_trajectory(samples_xy: Array, size: int = 15) -> Array:
    """
    Build motion-blur kernel Q from a discrete trajectory.
    samples_xy: (N,2) relative (dx,dy) shifts in HR-grid pixels.
    size: square kernel side length (clip at edges).
    """
    Q = np.zeros((size, size), np.float32)
    c = (size - 1) / 2.0
    for dx, dy in samples_xy:
        x = c + dx
        y = c + dy
        ix, iy = int(np.floor(x)), int(np.floor(y))
        fx, fy = x - ix, y - iy
        # bilinear splat to four neighbors
        for ox in (0, 1):
            for oy in (0, 1):
                xi, yi = ix + ox, iy + oy
                if 0 <= xi < size and 0 <= yi < size:
                    w = (1 - fx if ox == 0 else fx) * (1 - fy if oy == 0 else fy)
                    Q[yi, xi] += w
    s = Q.sum()
    if s > 0:
        Q /= s
    return Q


def _fft_conv2_same(img: Array, k: Array, boundary: str = "circular") -> Array:
    """FFT 2D convolution, same size, circular or reflected boundary."""
    h, w = img.shape
    kh, kw = k.shape
    if boundary == "reflect":
        pad_y, pad_x = kh // 2, kw // 2
        imgp = np.pad(img, ((pad_y, pad_y), (pad_x, pad_x)), mode="reflect")
        H, W = imgp.shape
        K = np.fft.rfftn(_pad_kernel_to(k, H, W))
        X = np.fft.rfftn(imgp)
        Y = X * K
        out_full = np.fft.irfftn(Y, s=(H, W)).astype(np.float32)
        return out_full[pad_y:pad_y + h, pad_x:pad_x + w]
    # circular
    K = np.fft.rfftn(_pad_kernel_to(k, h, w))
    X = np.fft.rfftn(img)
    Y = X * K
    out = np.fft.irfftn(Y, s=(h, w)).astype(np.float32)
    return out


def _pad_kernel_to(k: Array, H: int, W: int) -> Array:
    """Center the kernel (FFT shift) and pad to H×W."""
    kh, kw = k.shape
    kt = np.zeros((H, W), np.float32)
    ky, kx = (kh // 2), (kw // 2)
    kt[:kh, :kw] = np.roll(np.roll(k, -ky, axis=0), -kx, axis=1)
    return kt


def rotate180(k: Array) -> Array:
    return np.flip(np.flip(k, axis=0), axis=1)


# ----------------------------
# Downsampling and adjoint
# ----------------------------

def D_forward(x: Array, f: int, prefilter: bool, boundary: str) -> Array:
    if f == 1:
        return x
    if prefilter:
        b = build_box_kernel(f)
        x = _fft_conv2_same(x, b, boundary)
    return x[::f, ::f].copy()


def D_adjoint(y: Array, f: int) -> Array:
    if f == 1:
        return y
    h, w = y.shape
    X = np.zeros((h * f, w * f), np.float32)
    X[::f, ::f] = y
    return X


# ----------------------------
# TV operators
# ----------------------------

def grad_forward(u: Array) -> Tuple[Array, Array]:
    gx = np.roll(u, -1, axis=1) - u
    gy = np.roll(u, -1, axis=0) - u
    return gx, gy


def div_adjoint(px: Array, py: Array) -> Array:
    """Divergence (∇*) corresponds to backward differences."""
    dx = px - np.roll(px, 1, axis=1)
    dy = py - np.roll(py, 1, axis=0)
    return dx + dy


def shrink(a: Array, tau: float) -> Array:
    return np.sign(a) * np.maximum(np.abs(a) - tau, 0.0)


def shrink_iso(px: Array, py: Array, tau: float) -> Tuple[Array, Array]:
    mag = np.sqrt(px * px + py * py) + 1e-12
    scale = np.maximum(1.0 - tau / mag, 0.0)
    return px * scale, py * scale


# ----------------------------
# Forward and adjoint operator A_k
# ----------------------------

def A_forward(J: Array, B: Array, Q: Array, f: int, prefilter: bool, boundary: str) -> Array:
    t1 = _fft_conv2_same(J, B, boundary)
    t2 = _fft_conv2_same(t1, Q, boundary)
    y = D_forward(t2, f, prefilter, boundary)
    return y


def A_adjoint(R: Array, B: Array, Q: Array, f: int, boundary: str) -> Array:
    u = D_adjoint(R, f)
    t1 = _fft_conv2_same(u, rotate180(Q), boundary)
    t2 = _fft_conv2_same(t1, rotate180(B), boundary)
    return t2


# ----------------------------
# Wiener initialization
# ----------------------------

def wiener_initialization(
    I_list: List[Array],
    Q_list: List[Array],
    B: Array,
    f: int,
    alpha: float,
    prefilter: bool,
    boundary: str,
) -> Array:
    acc = None
    Hh, Hw = None, None
    # precompute spectra at HR dimensions
    for k, I in enumerate(I_list):
        U = D_adjoint(I, f)
        if acc is None:
            acc = np.zeros_like(U, dtype=np.float32)
            Hh, Hw = acc.shape
        Hk = np.fft.rfftn(_pad_kernel_to(_fft_conv2_same(Q_list[k], B, "circular"), Hh, Hw))
        Uk = np.fft.rfftn(U)
        Jk_hat = (np.conj(Hk) * Uk) / (np.abs(Hk) ** 2 + alpha)
        Jk = np.fft.irfftn(Jk_hat, s=(Hh, Hw)).astype(np.float32)
        acc += Jk
    J0 = acc / max(len(I_list), 1)
    # light TV denoise (1–2 soft-threshold steps)
    gx, gy = grad_forward(J0)
    if True:
        tau = 0.01
        px, py = shrink_iso(gx, gy, tau)
        J0 = J0 - 0.2 * div_adjoint(px - gx, py - gy)
    return J0


# ----------------------------
# CG solver for operator L(X)
# ----------------------------

def cg_solve(
    apply_L: Callable[[Array], Array],
    rhs: Array,
    x0: Array,
    tol: float,
    maxit: int,
) -> Array:
    x = x0.copy()
    r = rhs - apply_L(x)
    p = r.copy()
    rs_old = float(np.sum(r * r))
    for _ in range(maxit):
        Ap = apply_L(p)
        denom = float(np.sum(p * Ap)) + 1e-12
        alpha = rs_old / denom
        x = x + alpha * p
        r = r - alpha * Ap
        rs_new = float(np.sum(r * r))
        if rs_new ** 0.5 < tol:
            break
        p = r + (rs_new / (rs_old + 1e-12)) * p
        rs_old = rs_new
    return x


# ----------------------------
# TV-regularized refinement (Split-Bregman/ADMM)
# ----------------------------

def tv_refine_split_bregman(
    I_list: List[Array],
    Q_list: List[Array],
    B: Array,
    f: int,
    params: SRParams,
    J_init: Array,
) -> Array:
    J = J_init.copy()
    px = np.zeros_like(J); py = np.zeros_like(J)
    bx = np.zeros_like(J); by = np.zeros_like(J)
    mu = params.mu

    def apply_L(X: Array) -> Array:
        S = np.zeros_like(X)
        for k in range(len(I_list)):
            S += A_adjoint(A_forward(X, B, Q_list[k], f, params.prefilter, params.boundary),
                           B, Q_list[k], f, params.boundary)
        gx, gy = grad_forward(X)
        S += mu * div_adjoint(gx, gy)  # ∇*∇
        return S

    rhs_static = np.zeros_like(J)
    for k in range(len(I_list)):
        rhs_static += A_adjoint(I_list[k], B, Q_list[k], f, params.boundary)

    for _ in range(params.max_iter):
        # (a) J update with CG
        rhs = rhs_static + mu * div_adjoint(px - bx, py - by)
        J_new = cg_solve(apply_L, rhs, J, tol=params.cg_tol, maxit=params.cg_maxit)

        # (b) P update (gradient shrinkage)
        gx, gy = grad_forward(J_new)
        tau = params.lambda_tv / mu
        if params.tv_isotropic:
            px_new, py_new = shrink_iso(gx + bx, gy + by, tau)
        else:
            px_new, py_new = shrink(gx + bx, tau), shrink(gy + by, tau)

        # (c) Bregman update
        bx_new = bx + (gx - px_new)
        by_new = by + (gy - py_new)

        # stopping criterion
        r_pr = np.sqrt(np.sum((gx - px_new) ** 2) + np.sum((gy - py_new) ** 2))
        r_du = mu * np.sqrt(np.sum((px_new - px) ** 2) + np.sum((py_new - py) ** 2))
        if r_pr < params.eps_abs and r_du < params.eps_abs:
            J = J_new
            break

        J, px, py, bx, by = J_new, px_new, py_new, bx_new, by_new

    return J


# ----------------------------
# Normalization / scaling
# ----------------------------

def normalize_and_scale(J: Array, params: SRParams) -> Array:
    if params.remove_dc:
        J = J - float(J.mean())

    lo_p, hi_p = params.robust_clip
    lo = np.percentile(J, lo_p * 100.0)
    hi = np.percentile(J, hi_p * 100.0)
    if hi <= lo:
        hi = lo + 1e-6
    Jn = np.clip((J - lo) / (hi - lo), 0.0, 1.0)
    return Jn


# ----------------------------
# MAIN FILTER (all stages)
# ----------------------------

def superres_filter(
    img: NDArray,
    params: Optional[SRParams] = None,
    motion_kernels: Optional[List[Array]] = None,
    trajectories: Optional[List[Array]] = None,
) -> NDArray:
    """
    Filter an image through the super-resolution + TV pipeline.
    - img: LR image (H×W) or (H×W×3), dtype uint8/uint16/float.
    - params: SRParams.
    - motion_kernels: Q_k kernels (None uses an identity kernel).
    - trajectories: alternative to motion_kernels; each is (N,2) samples of (dx,dy).
    Returns: params.output_bitdepth format, otherwise float [0,1].
    """
    if params is None:
        params = SRParams()

    # 1) convert to [0,1] float and split channels
    in_float = _to_float01(img)
    chs = _split_channels(in_float)

    # 2) construct B and Q kernels
    B = build_box_kernel(params.scale)

    if motion_kernels is None:
        if trajectories is not None:
            motion_kernels = [build_motion_kernel_from_trajectory(tr, size=15) for tr in trajectories]
        else:
            # single frame without motion → delta kernel
            motion_kernels = [np.array([[1.0]], dtype=np.float32)]

    # 3) build the LR frame list; repeat a single input K=len(Q_list) times
    K = len(motion_kernels)
    I_list_channels: List[List[Array]] = []
    for c in chs:
        I_list_channels.append([c for _ in range(K)])

    # 4) process each channel
    out_channels: List[Array] = []
    for c_idx, c in enumerate(chs):
        I_list = I_list_channels[c_idx]
        Q_list = motion_kernels

        # 5) Wiener initialization
        J0 = wiener_initialization(I_list, Q_list, B, params.scale, params.alpha_wiener,
                                   params.prefilter, params.boundary)

        # 6) TV refinement
        J = tv_refine_split_bregman(I_list, Q_list, B, params.scale, params, J0)

        # 7) normalization
        Jn = normalize_and_scale(J, params)
        out_channels.append(Jn)

    # 8) restore requested bit depth
    out_img = _merge_channels(out_channels)
    return _from_float01(out_img, params.output_bitdepth)
