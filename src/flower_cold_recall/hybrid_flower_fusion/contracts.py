"""Explicit data contracts for M2 multi-channel score calibration and rank fusion."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class FusionHyperParams:
    channel_weights: dict[str, float] = field(
        default_factory=lambda: {
            "variety_bm25": 0.45,
            "vase_semantic": 0.30,
            "florist_repurchase": 0.25,
        }
    )
    rrf_k: float = 60.0
    rrf_blend: float = 0.65
    quantile_blend: float = 0.35
    logit_temperature: float = 1.25

    @classmethod
    def from_policy(cls, policy: dict[str, Any]) -> "FusionHyperParams":
        channels = policy.get("channels", {})
        fusion = policy.get("fusion", {})
        weights = {
            name: float(cfg.get("weight", 1.0))
            for name, cfg in channels.items()
            if isinstance(cfg, dict)
        }
        if not weights:
            weights = {
                "variety_bm25": 0.45,
                "vase_semantic": 0.30,
                "florist_repurchase": 0.25,
            }
        return cls(
            channel_weights=weights,
            rrf_k=max(1.0, float(fusion.get("rrf_k", 60.0))),
            rrf_blend=float(fusion.get("rrf_blend", 0.65)),
            quantile_blend=float(fusion.get("quantile_blend", 0.35)),
            logit_temperature=max(1e-3, float(fusion.get("logit_temperature", 1.25))),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel_weights": dict(sorted(self.channel_weights.items())),
            "rrf_k": self.rrf_k,
            "rrf_blend": self.rrf_blend,
            "quantile_blend": self.quantile_blend,
            "logit_temperature": self.logit_temperature,
        }


@dataclass(frozen=True)
class CalibratedCandidate:
    lot_id: str
    fused_rank: int
    rrf_score: float
    quantile_score: float
    blended_score: float
    posterior_prob: float
    channel_ranks: dict[str, int]
    channel_quantiles: dict[str, float]
    channel_raw_scores: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "fused_rank": self.fused_rank,
            "rrf_score": round(self.rrf_score, 8),
            "quantile_score": round(self.quantile_score, 8),
            "blended_score": round(self.blended_score, 8),
            "posterior_prob": round(self.posterior_prob, 8),
            "channel_ranks": dict(sorted(self.channel_ranks.items())),
            "channel_quantiles": {
                k: round(v, 6) for k, v in sorted(self.channel_quantiles.items())
            },
            "channel_raw_scores": {
                k: round(v, 6) for k, v in sorted(self.channel_raw_scores.items())
            },
        }


@dataclass(frozen=True)
class LogitStabilityReport:
    input_count: int
    temperature: float
    max_logit: float
    min_logit: float
    logsumexp_value: float
    probabilities: tuple[float, ...]
    prob_sum: float
    all_finite: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_count": self.input_count,
            "temperature": self.temperature,
            "max_logit": self.max_logit,
            "min_logit": self.min_logit,
            "logsumexp_value": round(self.logsumexp_value, 10),
            "probabilities": [round(p, 10) for p in self.probabilities],
            "prob_sum": round(self.prob_sum, 10),
            "all_finite": self.all_finite,
        }


@dataclass(frozen=True)
class FusionOutcome:
    query_id: str
    params: FusionHyperParams
    candidates: tuple[CalibratedCandidate, ...]
    logsumexp_partition: float
    channel_coverage: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "params": self.params.to_dict(),
            "candidate_count": len(self.candidates),
            "logsumexp_partition": round(self.logsumexp_partition, 10),
            "channel_coverage": dict(sorted(self.channel_coverage.items())),
            "candidates": [c.to_dict() for c in self.candidates],
        }
