"""M2 hybrid_flower_fusion public facade."""

from __future__ import annotations

from .contracts import (
    CalibratedCandidate,
    FusionHyperParams,
    FusionOutcome,
    LogitStabilityReport,
)
from .service import HybridFlowerFusionService

__all__ = [
    "CalibratedCandidate",
    "FusionHyperParams",
    "FusionOutcome",
    "HybridFlowerFusionService",
    "LogitStabilityReport",
]
