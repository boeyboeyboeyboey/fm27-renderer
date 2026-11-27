"""FM27 Unity bone-pose clip inspection and UE5 Manny conversion tools."""

from .bone_map import (
    FM27_BONES_86,
    FM27_CANONICAL_REF_BASIS_UNITY,
    FM27_TO_MANNY_BONES,
    UNMAPPED_FM27_BONES,
    get_fm27_canonical_ue5_ref_quats,
    select_bone_profile,
)

__all__ = [
    "FM27_BONES_86",
    "FM27_CANONICAL_REF_BASIS_UNITY",
    "FM27_TO_MANNY_BONES",
    "UNMAPPED_FM27_BONES",
    "convert_clip",
    "get_fm27_canonical_ue5_ref_quats",
    "read_fm27_clip",
    "select_bone_profile",
    "verify_converted_clip",
]


def __getattr__(name: str):
    if name in {"convert_clip", "read_fm27_clip", "verify_converted_clip"}:
        from . import converter

        return getattr(converter, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
