"""Classical histology image-processing algorithms (stain- and disease-agnostic).

Includes:
- Colour normalization: Reinhard (CIE Lab), Macenko (OD SVD), White-balance (Gray World)
- Stain separation (Ruifrok & Johnston color deconvolution): H&E, H-DAB, Masson Trichrome, PAS, VVG
- Filtering: Gaussian, Median, Bilateral, Sobel edge magnitude, Unsharp mask, CLAHE
- Thresholding & Morphology: Manual, Otsu, Adaptive local, Yen, Triangle, Multi-Otsu + open/close/fill
"""
from __future__ import annotations

import warnings
from typing import Any

import numpy as np
from scipy.ndimage import binary_fill_holes, gaussian_filter, median_filter, sobel
from skimage import color, exposure, filters, morphology

# Ruifrok & Johnston / standard optical density (OD) stain matrices (rows = stain RGB OD vectors)
STAIN_MATRICES: dict[str, dict[str, Any]] = {
    "H&E": {
        "names": ["Hematoxylin", "Eosin", "Residual"],
        "matrix": np.array(
            [
                [0.650, 0.704, 0.286],
                [0.072, 0.990, 0.105],
                [0.268, 0.570, 0.776],
            ],
            dtype=np.float64,
        ),
    },
    "H-DAB": {
        "names": ["Hematoxylin", "DAB", "Residual"],
        "matrix": np.array(
            [
                [0.650, 0.704, 0.286],
                [0.268, 0.570, 0.776],
                [0.711, 0.424, 0.562],
            ],
            dtype=np.float64,
        ),
    },
    "Masson Trichrome": {
        "names": ["Hematoxylin", "Muscle/Red", "Collagen/Blue"],
        "matrix": np.array(
            [
                [0.7995, 0.5914, 0.1053],
                [0.0999, 0.7374, 0.6680],
                [0.5926, 0.3264, 0.7367],
            ],
            dtype=np.float64,
        ),
    },
    "PAS": {
        "names": ["Hematoxylin", "PAS/Magenta", "Residual"],
        "matrix": np.array(
            [
                [0.650, 0.704, 0.286],
                [0.175, 0.972, 0.155],
                [0.739, 0.296, 0.605],
            ],
            dtype=np.float64,
        ),
    },
    "VVG-Elastic": {
        "names": ["Elastin/Black", "Collagen/Pink", "Residual"],
        "matrix": np.array(
            [
                [0.577, 0.577, 0.577],
                [0.105, 0.935, 0.338],
                [0.809, 0.278, 0.518],
            ],
            dtype=np.float64,
        ),
    },
}

# Reference CIE Lab statistics (standard brightfield histology H&E target)
DEFAULT_LAB_REF = {
    "mean": np.array([76.0, 14.0, -8.5], dtype=np.float64),
    "std": np.array([17.5, 11.5, 9.2], dtype=np.float64),
}


def _normalize_rows(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.maximum(norms, 1e-8)


def _rgb_to_od(rgb: np.ndarray, io: float = 240.0) -> np.ndarray:
    img = np.clip(rgb.astype(np.float64), 1.0, 255.0)
    return -np.log(img / io)


def _od_to_rgb(od: np.ndarray, io: float = 240.0) -> np.ndarray:
    return np.clip(io * np.exp(-od), 0.0, 255.0).astype(np.uint8)


def color_normalize_reinhard(rgb: np.ndarray, target_preset: str = "he_standard") -> np.ndarray:
    presets = {
        "he_standard": (np.array([76.0, 14.0, -8.5]), np.array([17.5, 11.5, 9.2])),
        "bright_neutral": (np.array([82.0, 4.0, -2.0]), np.array([15.0, 8.0, 7.0])),
        "masson_balanced": (np.array([72.0, 6.0, -10.0]), np.array([18.0, 14.0, 12.0])),
    }
    t_mean, t_std = presets.get(target_preset, presets["he_standard"])
    lab = color.rgb2lab(rgb.astype(np.float64) / 255.0)
    for c in range(3):
        ch = lab[..., c]
        s_mean = float(ch.mean())
        s_std = max(float(ch.std()), 1e-6)
        lab[..., c] = (ch - s_mean) * (t_std[c] / s_std) + t_mean[c]
    # Clip valid Lab ranges softly and convert back to sRGB (expected minor gamut clipping)
    lab[..., 0] = np.clip(lab[..., 0], 0.0, 100.0)
    lab[..., 1] = np.clip(lab[..., 1], -110.0, 110.0)
    lab[..., 2] = np.clip(lab[..., 2], -110.0, 110.0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        rgb_out = color.lab2rgb(lab)
    return np.clip(rgb_out * 255.0, 0.0, 255.0).astype(np.uint8)


def color_normalize_macenko(rgb: np.ndarray, alpha: float = 1.0, beta: float = 0.12) -> tuple[np.ndarray, dict[str, Any]]:
    """Macenko SVD stain normalization in Optical Density space."""
    io = 240.0
    h, w, _ = rgb.shape
    od = _rgb_to_od(rgb, io=io).reshape(-1, 3)
    od_hat = od[np.all(od > beta, axis=1)]

    if od_hat.shape[0] < 64:
        return rgb.copy(), {"note": "Insufficient tissue pixels for Macenko SVD; returned original"}

    # Eigenvectors of covariance matrix of OD values
    cov = np.cov(od_hat.T)
    eigvals, eigvecs = np.linalg.eigh(cov)
    # Two largest eigenvectors span stain plane
    plane = eigvecs[:, 1:3]
    that = od_hat @ plane
    phi = np.arctan2(that[:, 1], that[:, 0])
    min_phi = np.percentile(phi, alpha)
    max_phi = np.percentile(phi, 100.0 - alpha)

    v1 = plane @ np.array([np.cos(min_phi), np.sin(min_phi)])
    v2 = plane @ np.array([np.cos(max_phi), np.sin(max_phi)])
    if v1[0] > v2[0]:
        he_mat = np.array([v1, v2])
    else:
        he_mat = np.array([v2, v1])
    he_mat = _normalize_rows(he_mat)

    # Target standard H&E OD vectors
    he_ref = _normalize_rows(np.array([[0.5626, 0.7201, 0.4062], [0.2159, 0.8012, 0.5581]]))
    max_c_ref = np.array([1.9705, 1.0308])

    c_conc, _, _, _ = np.linalg.lstsq(he_mat.T, od.T, rcond=None)
    max_c = np.maximum(np.percentile(c_conc, 99, axis=1), 1e-4)
    c_norm = c_conc * (max_c_ref[:, None] / max_c[:, None])
    od_norm = (he_ref.T @ c_norm).T.reshape(h, w, 3)
    out = _od_to_rgb(od_norm, io=io)
    return out, {
        "estimated_stain_1": [round(float(x), 3) for x in he_mat[0]],
        "estimated_stain_2": [round(float(x), 3) for x in he_mat[1]],
        "tissue_pixels_used": int(od_hat.shape[0]),
    }


def color_normalize_gray_world(rgb: np.ndarray) -> np.ndarray:
    arr = rgb.astype(np.float64)
    means = np.maximum(arr.mean(axis=(0, 1)), 1e-6)
    target = means.mean()
    out = arr * (target / means)[None, None, :]
    return np.clip(out, 0, 255).astype(np.uint8)


def stain_deconvolution(
    rgb: np.ndarray,
    stain: str = "H&E",
    channel: int = 0,
    output_mode: str = "rgb_reconstructed",
) -> tuple[np.ndarray, dict[str, Any]]:
    """Separate histological stains using Beer-Lambert Optical Density deconvolution."""
    spec = STAIN_MATRICES.get(stain, STAIN_MATRICES["H&E"])
    mat = _normalize_rows(spec["matrix"])
    inv_mat = np.linalg.inv(mat)

    od = _rgb_to_od(rgb, io=240.0)
    conc = od @ inv_mat
    conc = np.maximum(conc, 0.0)
    ch_idx = max(0, min(channel, 2))
    selected = conc[..., ch_idx]

    if output_mode == "intensity":
        # Brighter = stronger stain concentration
        scaled = exposure.rescale_intensity(selected, in_range=(0.0, max(float(np.percentile(selected, 99.5)), 0.5)), out_range=(0, 255)).astype(np.uint8)
        out_rgb = np.stack([scaled] * 3, axis=-1)
    else:
        # Reconstruct RGB appearance of ONLY the isolated stain vector
        only = np.zeros_like(conc)
        only[..., ch_idx] = selected
        od_only = only @ mat
        out_rgb = _od_to_rgb(od_only, io=240.0)

    return out_rgb, {
        "stain_matrix": stain,
        "selected_channel": spec["names"][ch_idx],
        "channel_names": spec["names"],
        "mean_od": round(float(selected.mean()), 4),
        "p95_od": round(float(np.percentile(selected, 95)), 4),
    }


def apply_filter(rgb: np.ndarray, method: str = "gaussian", params: dict[str, Any] | None = None) -> tuple[np.ndarray, dict[str, Any]]:
    p = params or {}
    if method == "gaussian":
        sigma = float(p.get("sigma", 1.5))
        sigma = max(0.2, min(sigma, 10.0))
        out = np.stack([gaussian_filter(rgb[..., c].astype(np.float32), sigma=sigma) for c in range(3)], axis=-1)
        return np.clip(out, 0, 255).astype(np.uint8), {"filter": "gaussian", "sigma": sigma}

    if method == "median":
        size = int(p.get("size", 3))
        size = max(3, min(size if size % 2 == 1 else size + 1, 11))
        out = np.stack([median_filter(rgb[..., c], size=size) for c in range(3)], axis=-1)
        return out.astype(np.uint8), {"filter": "median", "kernel_size": size}

    if method == "unsharp":
        sigma = float(p.get("sigma", 1.5))
        amount = float(p.get("amount", 1.2))
        blur = np.stack([gaussian_filter(rgb[..., c].astype(np.float32), sigma=sigma) for c in range(3)], axis=-1)
        out = rgb.astype(np.float32) + amount * (rgb.astype(np.float32) - blur)
        return np.clip(out, 0, 255).astype(np.uint8), {"filter": "unsharp_mask", "sigma": sigma, "amount": amount}

    if method == "sobel":
        gray = color.rgb2gray(rgb)
        gx = sobel(gray, axis=1)
        gy = sobel(gray, axis=0)
        mag = np.hypot(gx, gy)
        mag_u8 = np.clip((mag / max(float(np.percentile(mag, 99.0)), 1e-6)) * 255.0, 0, 255).astype(np.uint8)
        return np.stack([mag_u8] * 3, axis=-1), {"filter": "sobel_magnitude", "mean_gradient": round(float(mag.mean()), 4)}

    if method == "clahe":
        clip = float(p.get("clip_limit", 0.02))
        clip = max(0.005, min(clip, 0.2))
        lab = color.rgb2lab(rgb.astype(np.float64) / 255.0)
        l_norm = np.clip(lab[..., 0] / 100.0, 0.0, 1.0)
        l_eq = exposure.equalize_adapthist(l_norm, clip_limit=clip)
        lab[..., 0] = l_eq * 100.0
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            out = np.clip(color.lab2rgb(lab) * 255.0, 0, 255).astype(np.uint8)
        return out, {"filter": "clahe_lab", "clip_limit": clip}

    return rgb.copy(), {"filter": "none"}


def apply_threshold(
    rgb: np.ndarray,
    method: str = "otsu",
    params: dict[str, Any] | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    p = params or {}
    invert = bool(p.get("invert", True))  # In brightfield histology, dark structures are foreground
    source = str(p.get("source", "grayscale"))
    morph_op = str(p.get("morph", "none"))
    radius = max(1, min(int(p.get("morph_radius", 2)), 10))

    if source == "saturation":
        gray = color.rgb2hsv(rgb)[..., 1]
    elif source == "od_mean":
        gray = _rgb_to_od(rgb).mean(axis=-1)
        invert = False
    else:
        gray = color.rgb2gray(rgb)

    if method == "manual":
        thr = float(p.get("threshold", 0.72))
        mask = (gray < thr) if invert else (gray > thr)
    elif method == "adaptive":
        block = int(p.get("block_size", 51))
        block = max(11, min(block if block % 2 == 1 else block + 1, 201))
        offset = float(p.get("offset", 0.04))
        local_t = filters.threshold_local(gray, block_size=block, offset=offset)
        mask = (gray < local_t) if invert else (gray > local_t)
        thr = float(local_t.mean())
    elif method == "yen":
        thr = float(filters.threshold_yen(gray))
        mask = (gray < thr) if invert else (gray > thr)
    elif method == "triangle":
        thr = float(filters.threshold_triangle(gray))
        mask = (gray < thr) if invert else (gray > thr)
    elif method == "multi_otsu":
        classes = max(3, min(int(p.get("classes", 3)), 4))
        thrs = filters.threshold_multiotsu(gray, classes=classes)
        regions = np.digitize(gray, bins=thrs)
        # Map discrete classes to clean teal/amber/slate palette
        palette = np.array([[22, 34, 48], [20, 148, 136], [228, 166, 46], [244, 241, 243]], dtype=np.uint8)
        return palette[regions], {
            "method": "multi_otsu",
            "thresholds": [round(float(t), 4) for t in thrs],
            "class_fractions": [round(float((regions == c).mean()), 4) for c in range(classes)],
        }
    else:
        thr = float(filters.threshold_otsu(gray))
        mask = (gray < thr) if invert else (gray > thr)

    selem = morphology.disk(radius)
    if morph_op == "open":
        mask = morphology.opening(mask, selem)
    elif morph_op == "close":
        mask = morphology.closing(mask, selem)
    elif morph_op == "open_close":
        mask = morphology.closing(morphology.opening(mask, selem), selem)
    elif morph_op == "fill_holes":
        mask = binary_fill_holes(mask)

    # Render semi-transparent teal mask overlay blended cleanly onto original tissue
    overlay = rgb.astype(np.float32).copy()
    mask_color = np.array([20.0, 184.0, 166.0], dtype=np.float32)
    overlay[mask] = overlay[mask] * 0.42 + mask_color * 0.58
    fg_fraction = float(mask.mean())
    return np.clip(overlay, 0, 255).astype(np.uint8), {
        "method": method,
        "threshold": round(thr, 4),
        "foreground_fraction": round(fg_fraction, 4),
        "foreground_pct": round(fg_fraction * 100.0, 2),
        "morph_op": morph_op,
    }


def run_processing_pipeline(rgb: np.ndarray, operation: str, params: dict[str, Any] | None = None) -> tuple[np.ndarray, dict[str, Any]]:
    """Dispatch single classical operation or chained pipeline."""
    p = params or {}
    if operation == "normalize":
        method = str(p.get("method", "reinhard"))
        if method == "macenko":
            out, stats = color_normalize_macenko(rgb)
            return out, {"operation": "normalize_macenko", **stats}
        if method == "gray_world":
            return color_normalize_gray_world(rgb), {"operation": "normalize_gray_world"}
        preset = str(p.get("preset", "he_standard"))
        return color_normalize_reinhard(rgb, preset), {"operation": "normalize_reinhard", "preset": preset}

    if operation == "stain_deconvolution":
        out, stats = stain_deconvolution(
            rgb,
            stain=str(p.get("stain", "H&E")),
            channel=int(p.get("channel", 0)),
            output_mode=str(p.get("output_mode", "rgb_reconstructed")),
        )
        return out, {"operation": "stain_deconvolution", **stats}

    if operation == "filter":
        out, stats = apply_filter(rgb, method=str(p.get("method", "gaussian")), params=p)
        return out, {"operation": "filter", **stats}

    if operation == "threshold":
        out, stats = apply_threshold(rgb, method=str(p.get("method", "otsu")), params=p)
        return out, {"operation": "threshold", **stats}

    if operation == "pipeline":
        cur = rgb.copy()
        steps_report = []
        for step in p.get("steps", []):
            cur, st = run_processing_pipeline(cur, step.get("operation", ""), step.get("params", {}))
            steps_report.append(st)
        return cur, {"operation": "pipeline", "steps": steps_report}

    return rgb.copy(), {"operation": "identity"}
