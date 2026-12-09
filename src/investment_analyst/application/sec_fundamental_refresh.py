"""Independent append-only SEC refresh for one catalog-backed issuer."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol, TypeVar

from investment_analyst.analytics.valuation import (
    CorporateValuationPersistencePipeline,
    CorporateValuationRequest,
    CorporateValuationService,
    ValuationPersistenceSummary,
)
from investment_analyst.application.sec_fundamental_refresh_models import (
    SecIssuerFundamentalRefreshRequest,
    SecIssuerFundamentalRefreshStage,
    SecIssuerFundamentalRefreshSummary,
)
from investment_analyst.core.models import DataQuality
from investment_analyst.providers.asset_config import SecAssetConfiguration
from investment_analyst.providers.fundamentals.sec_companyfacts_normalizer import (
    sec_fundamental_query_transformation_versions,
)
from investment_analyst.providers.fundamentals.sec_diagnostic_models import (
    SecFundamentalDiagnosticRequest,
    SecFundamentalDiagnosticRunSummary,
)
from investment_analyst.providers.fundamentals.sec_metric_models import (
    SecFundamentalMetricImportSummary,
    SecFundamentalMetricRequest,
)
from investment_analyst.providers.fundamentals.sec_observation_pipeline import (
    SecObservationImportSummary,
)
from investment_analyst.providers.fundamentals.sec_pipeline import (
    SecIssuerImportSummary,
)
from investment_analyst.storage import LocalStorage

_StageResult = TypeVar("_StageResult")


class _FetchPipeline(Protocol):
    def run(self) -> SecIssuerImportSummary:
        """Persist or reuse both SEC raw snapshots."""
        ...


class _ObservationPipeline(Protocol):
    def run(self) -> SecObservationImportSummary:
        """Normalize the latest compatible SEC snapshots."""
        ...


class _MetricPipeline(Protocol):
    def run(
        self,
        request: SecFundamentalMetricRequest,
    ) -> SecFundamentalMetricImportSummary:
        """Persist deterministic fundamental metrics."""
        ...


class _DiagnosticPipeline(Protocol):
    def run(
        self,
        request: SecFundamentalDiagnosticRequest,
    ) -> SecFundamentalDiagnosticRunSummary:
        """Persist one independent fundamental diagnostic."""
        ...


class SecIssuerFundamentalRefreshError(RuntimeError):
    """Base error for one issuer-only SEC refresh."""


class SecIssuerFundamentalRefreshStageError(SecIssuerFundamentalRefreshError):
    """Identify the failed stage while preserving earlier persisted progress."""

    def __init__(
        self,
        stage: SecIssuerFundamentalRefreshStage,
        cause: Exception,
    ) -> None:
        self.stage = stage
        self.cause = cause
        super().__init__(f"{stage.value} failed: {cause}")


class SecIssuerFundamentalKnownAtTooEarlyError(SecIssuerFundamentalRefreshError):
    """Raised after ingestion when an explicit cut predates issuer evidence."""

    def __init__(
        self,
        *,
        requested_known_at: datetime,
        minimum_known_at: datetime,
    ) -> None:
        self.requested_known_at = requested_known_at
        self.minimum_known_at = minimum_known_at
        super().__init__(
            f"known_at {requested_known_at.isoformat()} predates SEC evidence available at "
            f"{minimum_known_at.isoformat()}"
        )


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SecIssuerFundamentalRefreshPipeline:
    """Fetch, normalize, calculate, and diagnose one SEC issuer in order."""

    def __init__(
        self,
        storage: LocalStorage,
        *,
        configuration: SecAssetConfiguration,
        fetch_pipeline: _FetchPipeline,
        observation_pipeline: _ObservationPipeline,
        metric_pipeline: _MetricPipeline,
        diagnostic_pipeline: _DiagnosticPipeline,
        valuation_service: CorporateValuationService | None = None,
        valuation_pipeline: CorporateValuationPersistencePipeline | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        storage.require_open()
        self._storage = storage
        self._configuration = configuration
        self._fetch_pipeline = fetch_pipeline
        self._observation_pipeline = observation_pipeline
        self._metric_pipeline = metric_pipeline
        self._diagnostic_pipeline = diagnostic_pipeline
        if (valuation_service is None) != (valuation_pipeline is None):
            raise ValueError("valuation service and pipeline must be configured together")
        self._valuation_service = valuation_service
        self._valuation_pipeline = valuation_pipeline
        self._clock = clock

    def run(
        self,
        request: SecIssuerFundamentalRefreshRequest,
    ) -> SecIssuerFundamentalRefreshSummary:
        """Execute all stages once without rolling back successful earlier stages."""
        self._storage.require_open()
        if request.asset_id != self._configuration.asset_id:
            raise SecIssuerFundamentalRefreshError(
                "request asset_id does not match the configured SEC issuer"
            )
        if request.frequency.value not in self._configuration.supported_frequencies:
            supported = ", ".join(self._configuration.supported_frequencies)
            raise SecIssuerFundamentalRefreshError(
                f"{self._configuration.ticker} SEC fundamentals support only: {supported}"
            )

        fetch = self._run_stage(
            SecIssuerFundamentalRefreshStage.SEC_FETCH,
            self._fetch_pipeline.run,
        )
        if (
            fetch.asset_id != self._configuration.asset_id
            or fetch.cik != self._configuration.cik
            or fetch.documents_received != 2
            or not fetch.traceability_verified
        ):
            raise SecIssuerFundamentalRefreshStageError(
                SecIssuerFundamentalRefreshStage.SEC_FETCH,
                ValueError("SEC fetch returned an invalid issuer context"),
            )

        observations = self._run_stage(
            SecIssuerFundamentalRefreshStage.SEC_NORMALIZATION,
            self._observation_pipeline.run,
        )
        if (
            observations.asset_id != self._configuration.asset_id
            or not observations.traceability_verified
        ):
            raise SecIssuerFundamentalRefreshStageError(
                SecIssuerFundamentalRefreshStage.SEC_NORMALIZATION,
                ValueError("SEC normalization returned an invalid issuer context"),
            )

        effective_known_at = self._resolve_known_at(request)
        metrics = self._run_stage(
            SecIssuerFundamentalRefreshStage.FUNDAMENTAL_METRICS,
            lambda: self._metric_pipeline.run(
                SecFundamentalMetricRequest(
                    asset_id=self._configuration.asset_id,
                    known_at=effective_known_at,
                    frequency=request.frequency,
                )
            ),
        )
        if (
            metrics.asset_id != self._configuration.asset_id
            or metrics.known_at != effective_known_at
            or metrics.frequency is not request.frequency
            or not metrics.traceability_verified
        ):
            raise SecIssuerFundamentalRefreshStageError(
                SecIssuerFundamentalRefreshStage.FUNDAMENTAL_METRICS,
                ValueError("fundamental metrics returned an invalid issuer context"),
            )

        diagnostic = self._run_stage(
            SecIssuerFundamentalRefreshStage.FUNDAMENTAL_DIAGNOSTIC,
            lambda: self._diagnostic_pipeline.run(
                SecFundamentalDiagnosticRequest(
                    asset_id=self._configuration.asset_id,
                    known_at=effective_known_at,
                    frequency=request.frequency,
                )
            ),
        )
        if (
            diagnostic.asset_id != self._configuration.asset_id
            or diagnostic.known_at != effective_known_at
            or diagnostic.frequency is not request.frequency
            or not diagnostic.traceability_verified
        ):
            raise SecIssuerFundamentalRefreshStageError(
                SecIssuerFundamentalRefreshStage.FUNDAMENTAL_DIAGNOSTIC,
                ValueError("fundamental diagnostic returned an invalid issuer context"),
            )

        valuation = self._run_valuation(request, effective_known_at)

        return SecIssuerFundamentalRefreshSummary(
            asset_id=self._configuration.asset_id,
            source_id=self._configuration.companyfacts_source_id,
            request=request,
            effective_known_at=effective_known_at,
            fetched_at=fetch.retrieved_at,
            normalized_at=observations.normalized_at,
            documents_received=fetch.documents_received,
            raw_records_created=fetch.raw_records_created,
            raw_records_reused=fetch.raw_records_reused,
            facts_examined=observations.facts_examined,
            facts_selected=observations.facts_selected,
            observations_generated=observations.observations_generated,
            observations_created=observations.observations_created,
            observations_reused=observations.observations_reused,
            annual_observations=observations.annual_count,
            quarterly_observations=observations.quarterly_count,
            observation_field_counts=dict(observations.field_counts),
            observation_skipped_counts=dict(observations.skipped_counts),
            target_periods=metrics.target_periods,
            conflict_count=metrics.conflict_count,
            conflicts=metrics.conflicts,
            has_conflicts=metrics.has_conflicts,
            metric_results_created=(metrics.metrics_created + valuation.metric_results_created),
            metric_results_reused=(metrics.metrics_reused + valuation.metric_results_reused),
            valuation_metric_results_created=valuation.metric_results_created,
            valuation_metric_results_reused=valuation.metric_results_reused,
            valuation_metrics_not_evaluable=valuation.metrics_not_evaluable,
            metric_counts=metrics.metric_counts,
            metric_skipped_counts=metrics.skipped_counts,
            diagnostic_target_period_end=diagnostic.target_period_end,
            diagnostic_verdict=diagnostic.verdict,
            diagnostic_coverage=diagnostic.coverage,
            diagnostic_missing_requirements=diagnostic.missing_requirements,
            diagnostics_created=diagnostic.diagnostics_created,
            diagnostics_reused=diagnostic.diagnostics_reused,
            traceability_verified=True,
        )

    def _run_valuation(
        self,
        request: SecIssuerFundamentalRefreshRequest,
        effective_known_at: datetime,
    ) -> ValuationPersistenceSummary:
        if self._valuation_service is None or self._valuation_pipeline is None:
            return ValuationPersistenceSummary(
                definitions_created=0,
                definitions_reused=0,
                metric_results_created=0,
                metric_results_reused=0,
                metrics_not_evaluable=0,
                metrics_not_applicable=0,
            )
        return self._run_stage(
            SecIssuerFundamentalRefreshStage.CORPORATE_VALUATION,
            lambda: self._valuation_pipeline.persist(
                self._valuation_service.query(
                    CorporateValuationRequest(
                        asset_id=request.asset_id,
                        known_at=effective_known_at,
                        valuation_date=effective_known_at.date(),
                    )
                )
            ),
        )

    def _resolve_known_at(
        self,
        request: SecIssuerFundamentalRefreshRequest,
    ) -> datetime:
        minima = [
            minimum
            for version in sec_fundamental_query_transformation_versions(self._configuration)
            if (
                minimum := self._storage.observations.minimum_available_at(
                    asset_id=self._configuration.asset_id,
                    source_id=self._configuration.companyfacts_source_id,
                    frequency=request.frequency,
                    quality=DataQuality.VALID,
                    transformation_version=version,
                )
            )
            is not None
        ]
        minimum_known_at = min(minima) if minima else None
        effective = (
            request.requested_known_at
            if request.requested_known_at is not None
            else self._normalized_now()
        )
        if minimum_known_at is not None and effective < minimum_known_at:
            raise SecIssuerFundamentalKnownAtTooEarlyError(
                requested_known_at=effective,
                minimum_known_at=minimum_known_at,
            )
        return effective

    def _normalized_now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise SecIssuerFundamentalRefreshStageError(
                SecIssuerFundamentalRefreshStage.KNOWN_AT_RESOLUTION,
                ValueError("clock must return a timezone-aware datetime"),
            )
        return value.astimezone(UTC)

    @staticmethod
    def _run_stage(
        stage: SecIssuerFundamentalRefreshStage,
        operation: Callable[[], _StageResult],
    ) -> _StageResult:
        try:
            return operation()
        except (RuntimeError, ValueError) as error:
            raise SecIssuerFundamentalRefreshStageError(stage, error) from error


__all__ = [
    "SecIssuerFundamentalKnownAtTooEarlyError",
    "SecIssuerFundamentalRefreshError",
    "SecIssuerFundamentalRefreshPipeline",
    "SecIssuerFundamentalRefreshStageError",
]
