"""Public service facade for M2 hybrid_flower_fusion."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..floral_query_matcher.contracts import ChannelHit, MultiChannelRecallBundle
from .contracts import (
    FusionHyperParams,
    FusionOutcome,
    LogitStabilityReport,
)
from .rank_calibrator import (
    build_logit_stability_report,
    fuse_channels_calibrated,
    stable_logsumexp,
    stable_softmax,
)


class HybridFlowerFusionService:
    """Calibrates heterogeneous multi-channel floral recall scores with RRF and stable LogSumExp."""

    def __init__(self, policy: dict[str, Any] | None = None) -> None:
        self._params = (
            FusionHyperParams.from_policy(policy) if policy else FusionHyperParams()
        )

    @property
    def params(self) -> FusionHyperParams:
        return self._params

    def fuse_bundle(
        self,
        bundle: MultiChannelRecallBundle,
        override_params: FusionHyperParams | None = None,
    ) -> FusionOutcome:
        active_params = override_params or self._params
        return fuse_channels_calibrated(
            query_id=bundle.query_id,
            channel_hits=bundle.channel_hits,
            params=active_params,
        )

    def fuse_channel_payload(
        self,
        query_id: str,
        raw_channels: Mapping[str, Sequence[dict[str, Any]]],
        override_params: FusionHyperParams | None = None,
    ) -> FusionOutcome:
        converted: dict[str, tuple[ChannelHit, ...]] = {}
        for ch_name, rows in raw_channels.items():
            hits = tuple(
                ChannelHit(
                    lot_id=str(row["lot_id"]),
                    channel_name=ch_name,
                    raw_score=float(row["raw_score"]),
                    channel_rank=int(row.get("channel_rank", idx)),
                    matched_terms=tuple(str(t) for t in row.get("matched_terms", ())),
                    diagnostic_note=str(row.get("diagnostic_note", "")),
                )
                for idx, row in enumerate(rows, start=1)
            )
            converted[ch_name] = hits
        return fuse_channels_calibrated(
            query_id=query_id,
            channel_hits=converted,
            params=override_params or self._params,
        )

    def verify_scale_invariance(
        self,
        bundle: MultiChannelRecallBundle,
        target_channel: str,
        scale_factor: float,
    ) -> dict[str, Any]:
        """Scale a single channel's raw scores by scale_factor > 0 and assert identical rank order."""
        if scale_factor <= 0.0:
            raise ValueError("scale_factor must be strictly positive")
        baseline = self.fuse_bundle(bundle)
        scaled_channels: dict[str, tuple[ChannelHit, ...]] = {}
        for ch_name, hits in bundle.channel_hits.items():
            if ch_name == target_channel:
                scaled_channels[ch_name] = tuple(
                    ChannelHit(
                        lot_id=h.lot_id,
                        channel_name=h.channel_name,
                        raw_score=h.raw_score * scale_factor,
                        channel_rank=h.channel_rank,
                        matched_terms=h.matched_terms,
                        diagnostic_note=h.diagnostic_note,
                    )
                    for h in hits
                )
            else:
                scaled_channels[ch_name] = hits
        scaled = fuse_channels_calibrated(
            query_id=bundle.query_id,
            channel_hits=scaled_channels,
            params=self._params,
        )
        base_order = [c.lot_id for c in baseline.candidates]
        scaled_order = [c.lot_id for c in scaled.candidates]
        max_score_delta = max(
            (
                abs(a.blended_score - b.blended_score)
                for a, b in zip(baseline.candidates, scaled.candidates)
            ),
            default=0.0,
        )
        return {
            "target_channel": target_channel,
            "scale_factor": scale_factor,
            "order_identical": base_order == scaled_order,
            "baseline_order": base_order,
            "scaled_order": scaled_order,
            "max_blended_score_delta": round(max_score_delta, 12),
        }

    def check_logit_stability(
        self,
        logits: Sequence[float],
        temperature: float = 1.0,
    ) -> LogitStabilityReport:
        return build_logit_stability_report(logits, temperature=temperature)

    @staticmethod
    def logsumexp(logits: Sequence[float], temperature: float = 1.0) -> float:
        return stable_logsumexp(logits, temperature=temperature)

    @staticmethod
    def softmax(logits: Sequence[float], temperature: float = 1.0) -> tuple[float, ...]:
        return stable_softmax(logits, temperature=temperature)
