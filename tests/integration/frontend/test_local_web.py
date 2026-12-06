"""Socket-level tests for the loopback-only local web interface."""

import gzip
import hashlib
import http.client
import inspect
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID

import pytest
from pydantic import ValidationError

from investment_analyst.alerts.analytical_backtest import (
    AnalyticalBacktestRequest,
    AnalyticalBacktestResult,
    AnalyticalBacktestService,
)
from investment_analyst.alerts.analytical_rule_catalog import INITIAL_ANALYTICAL_RULES
from investment_analyst.alerts.analytical_rule_registry import (
    AnalyticalRuleRegistryStore,
)
from investment_analyst.alerts.analytical_state import AnalyticalScreeningStateStore
from investment_analyst.alerts.candidate_notifications import (
    CandidateNotification,
    CandidateNotificationPayload,
    CandidateNotificationStore,
    notification_id,
)
from investment_analyst.alerts.cazatiburones_notification_models import (
    CazatiburonesNotification,
    NotificationFamily,
)
from investment_analyst.alerts.cazatiburones_notification_models import (
    notification_id as cazatiburones_notification_id,
)
from investment_analyst.alerts.cazatiburones_notifications import CazatiburonesNotificationStore
from investment_analyst.alerts.desktop_notification_models import (
    MAX_RETAINED_DELIVERIES,
    MAX_STATE_BYTES,
    DesktopNotificationCapability,
    DesktopNotificationReason,
    DesktopNotificationStatus,
    DesktopNotificationTestResponse,
)
from investment_analyst.alerts.desktop_notifications import (
    DesktopNotificationChannelError,
    DesktopNotificationRateLimitError,
)
from investment_analyst.analytics.aapl_daily_report_models import AaplDailyDiagnosticReport
from investment_analyst.analytics.cazatiburones.declared_activity_models import (
    DeclaredActivityFeatureSet,
    DeclaredActivityQueryResult,
)
from investment_analyst.analytics.cazatiburones.institutional_change_models import (
    DescriptiveMetric,
)
from investment_analyst.analytics.consolidated_diagnostic_models import (
    ConsolidatedDiagnosticRequest,
)
from investment_analyst.analytics.crypto.derivatives_models import CryptoDerivativesQueryResult
from investment_analyst.analytics.fundamental_trend_models import (
    AaplFundamentalTrend,
    AaplFundamentalTrendRequest,
)
from investment_analyst.analytics.fundamentals.analysis_models import (
    AaplFundamentalAnalysisResult,
)
from investment_analyst.analytics.fundamentals.annual_horizon_models import (
    FundamentalAnnualHorizonsRequest,
    FundamentalAnnualHorizonsResult,
)
from investment_analyst.analytics.fundamentals.research_history_models import (
    AaplFundamentalResearchHistoryResult,
)
from investment_analyst.analytics.fundamentals.research_models import (
    AaplFundamentalResearchRequest,
    AaplFundamentalResearchResult,
)
from investment_analyst.analytics.listed_company_report_models import (
    ListedCompanyDiagnosticReport,
    ListedCompanyReportRequest,
)
from investment_analyst.analytics.market.chart_models import (
    AaplMarketChartRequest,
    CryptoSpotDailyMarketChart,
    CryptoSpotDailyMarketChartRequest,
    ListedMarketChart,
)
from investment_analyst.analytics.market.comparison_models import (
    MarketComparisonRequest,
    MarketMultiAssetComparisonResult,
)
from investment_analyst.analytics.market.intraday_models import IntradayInterval
from investment_analyst.analytics.market.pattern_models import (
    DailyMarketPatternsRequest,
    DailyMarketPatternsResult,
)
from investment_analyst.analytics.valuation import (
    CorporateValuationFilingOption,
    CorporateValuationFilingOptions,
    CorporateValuationFilingQuery,
    CorporateValuationFilingSelector,
    CorporateValuationHistory,
    CorporateValuationHistoryCoverage,
    CorporateValuationHistoryRequest,
    CorporateValuationHistoryRuleCoverage,
    CorporateValuationHistoryRuleEvaluation,
    CorporateValuationHistoryRuleRequest,
    CorporateValuationRequest,
    CorporateValuationSelectedFilingRequest,
    CorporateValuationSelectedFilingSnapshot,
    CorporateValuationSnapshot,
)
from investment_analyst.application.aapl_bootstrap_models import AaplWorkspaceBootstrapRequest
from investment_analyst.application.asset_preferences import (
    AssetPreferenceEntry,
    AssetPreferencesService,
    AssetPreferencesStore,
    AssetPreferencesUpdate,
    cli_seed_asset_preferences,
)
from investment_analyst.application.btc_intraday_models import (
    CryptoSpotIntradayChart,
    CryptoSpotIntradayChartRequest,
    CryptoSpotIntradayRefreshRequest,
    CryptoSpotIntradayRefreshSummary,
)
from investment_analyst.application.cazatiburones_universe_activity_models import (
    CazatiburonesUniverseActivityAsset,
    CazatiburonesUniverseActivityFamily,
    CazatiburonesUniverseActivityRequest,
    CazatiburonesUniverseActivityResult,
)
from investment_analyst.application.crypto_derivatives_models import CryptoDerivativesQueryRequest
from investment_analyst.application.crypto_spot_daily_models import (
    CryptoSpotDailyRefreshRequest,
    CryptoSpotDailyRefreshSummary,
)
from investment_analyst.application.facade import InvestmentAnalystApplication
from investment_analyst.application.listed_market_refresh_models import (
    ListedMarketRefreshRequest,
    ListedMarketRefreshSummary,
)
from investment_analyst.application.manual_operations import (
    ManualOperationKind,
    ManualOperationQueue,
    ManualOperationStateStore,
    ManualOperationStatus,
)
from investment_analyst.application.market_universe import (
    MarketAssetUniverse,
)
from investment_analyst.application.multi_asset_scheduler import (
    MultiAssetScheduler,
    MultiAssetScheduleStateStore,
    RegisteredScheduledJob,
    ScheduledJobAttempt,
    ScheduledJobAttemptStatus,
    ScheduledJobDefinition,
    ScheduledJobDomain,
    ScheduledJobExecution,
    ScheduledJobFailureCategory,
    ScheduledJobInvocation,
    scheduled_job_failure,
)
from investment_analyst.application.operational_alerts import (
    OperationalAlertMonitor,
    OperationalAlertStateStore,
)
from investment_analyst.application.operational_models import (
    AaplDailyRunState,
    AaplOperationalHealth,
)
from investment_analyst.application.peru_registry import (
    BvlRegistryRefreshRequest,
    BvlRegistryRefreshSummary,
)
from investment_analyst.application.read_cache_policy import DEFAULT_MAX_CACHE_ENTRIES
from investment_analyst.application.runtime import ApplicationRuntime, StorageLocationRequest
from investment_analyst.application.sec_declared_activity_refresh_models import (
    SecDeclaredActivityRefreshRequest,
    SecDeclaredActivityRefreshSummary,
)
from investment_analyst.application.sec_document_refresh_models import (
    SecPrimaryDocumentRefreshRequest,
    SecPrimaryDocumentRefreshSummary,
)
from investment_analyst.application.sec_document_timeline import (
    SecDocumentTimelineApplicationError,
)
from investment_analyst.application.sec_fundamental_refresh_models import (
    SecIssuerFundamentalRefreshRequest,
    SecIssuerFundamentalRefreshSummary,
)
from investment_analyst.application.universe_coverage_models import (
    CoverageCapability,
    EvidenceState,
    UniverseBvlRegistryCoverage,
    UniverseCoverageAsset,
    UniverseCoverageRequest,
    UniverseCoverageResult,
    UniverseFundamentalCoverage,
    UniverseMarketCoverage,
    UniverseValuationCoverage,
)
from investment_analyst.core.models import AssetClass, DataFrequency, UTCDateTime
from investment_analyst.evidence.sec_documents.timeline_models import (
    SecDocumentTimelineEntry,
    SecDocumentTimelineQuery,
    SecDocumentTimelineResult,
)
from investment_analyst.evidence.sec_institutional_observations.models import (
    InstitutionalObservationQuery,
    InstitutionalObservationQueryResult,
    InstitutionalObservationSummaryQueryResult,
)
from investment_analyst.frontend import local_web as local_web_module
from investment_analyst.frontend.local_schedule_jobs import (
    LocalWatchlistScheduleConfig,
    build_local_watchlist_jobs,
)
from investment_analyst.frontend.local_web import (
    _ASSETS,
    _MAX_READ_CACHE_ENTRIES,
    _MIN_GZIP_BYTES,
    AaplLocalController,
    AaplLocalHttpServer,
    AaplLocalRequestHandler,
    AaplLocalWebApplication,
    _manual_operation_result,
)
from investment_analyst.providers.fundamentals.sec_edgar import SecEdgarIdentity
from investment_analyst.providers.market.alpaca_stock import AlpacaCredentials
from investment_analyst.storage import DuckDBStore, StoragePaths
from investment_analyst.storage.read_dependency_signature import (
    ReadDependency,
    ReadDependencyKind,
    ReadDependencySignature,
)

_CANONICAL_STATIC_ASSETS = (
    "/assets/app-core.js",
    "/assets/app-analysis.js",
    "/assets/app-technical.js",
    "/assets/app-operations.js",
    "/assets/app-mesa.js",
    "/assets/app-cazatiburones.js",
    "/assets/app-shell.js",
    "/assets/app.js",
    "/assets/tokens.css",
    "/assets/styles-foundation.css",
    "/assets/styles-shell.css",
    "/assets/styles-mesa.css",
    "/assets/styles-analysis.css",
    "/assets/styles-technical.css",
    "/assets/styles-operations.css",
    "/assets/styles-cazatiburones.css",
    "/assets/styles.css",
)
_COMPOSED_JS_ASSETS = _CANONICAL_STATIC_ASSETS[:8]
_COMPOSED_CSS_ASSETS = _CANONICAL_STATIC_ASSETS[9:16]


def _read_composed_assets(root: str, routes: tuple[str, ...]) -> str:
    parts = []
    for route in routes:
        with urlopen(f"{root}{route}", timeout=5) as response:
            parts.append(response.read().decode("utf-8"))
    return "\n".join(parts)


def _read_composed_javascript(root: str) -> str:
    return _read_composed_assets(root, _COMPOSED_JS_ASSETS)


def _read_composed_stylesheet(root: str) -> str:
    components = _read_composed_assets(root, _COMPOSED_CSS_ASSETS)
    with urlopen(f"{root}/assets/styles.css", timeout=5) as response:
        manifest = response.read().decode("utf-8")
    manifest_tail = "\n".join(manifest.splitlines()[len(_COMPOSED_CSS_ASSETS) :])
    return f"{components}\n{manifest_tail}"


class _JsonResult:
    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload

    def to_json_dict(self) -> dict[str, object]:
        return self._payload


class _CountingCazatiburonesNotificationStore(CazatiburonesNotificationStore):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.load_calls = 0

    def load(self):  # type: ignore[no-untyped-def]
        self.load_calls += 1
        return super().load()


def _cazatiburones_notification(
    *, family: NotificationFamily, ordinal: int, created_at: datetime
) -> CazatiburonesNotification:
    candidate_id = UUID(int=ordinal)
    institutional = family == "institutional"
    return CazatiburonesNotification(
        family=family,
        notification_id=cazatiburones_notification_id(family, candidate_id),
        candidate_id=candidate_id,
        event_id=UUID(int=1000 + ordinal),
        metric_result_id=UUID(int=2000 + ordinal),
        snapshot_id=UUID(int=3000 + ordinal),
        asset_id="equity:us:aapl",
        rule_id=f"cazatiburones.{family}.test",
        metric_key=f"{family}.metric",
        algorithm_version="cazatiburones-test-v1",
        unit="ratio",
        value=Decimal(f"{ordinal}.000000000000000001"),
        available_at=created_at,
        created_at=created_at,
        input_observation_ids=(UUID(int=4000 + ordinal), UUID(int=5000 + ordinal)),
        manager_cik="0001350694" if institutional else None,
        report_period="2025-12-31" if institutional else None,
        prior_report_period="2025-09-30" if institutional else None,
        cusip="037833100" if institutional else None,
        title_of_class="COM" if institutional else None,
        put_call="call" if institutional else None,
    )


class _FakeRunner:
    def __init__(self) -> None:
        self.requests: list[AaplWorkspaceBootstrapRequest] = []

    def run(
        self,
        request: AaplWorkspaceBootstrapRequest,
        *,
        workspace: Path | None,
        alpaca_credentials: AlpacaCredentials,
        sec_identity: SecEdgarIdentity,
    ) -> AaplDailyRunState:
        del workspace, alpaca_credentials, sec_identity
        self.requests.append(request)
        return cast(AaplDailyRunState, _JsonResult({"status": "succeeded", "run_id": "test"}))

    def inspect(self, *, workspace: Path | None) -> AaplOperationalHealth:
        del workspace
        payload: dict[str, object] = {
            "status": "ready",
            "workspace": {"status": "ready"},
            "latest_run": None,
            "issues": [],
        }
        return cast(AaplOperationalHealth, _JsonResult(payload))


class _FakeAnalyticalBacktest:
    def __init__(self) -> None:
        self.requests: list[AnalyticalBacktestRequest] = []

    def run(self, request: AnalyticalBacktestRequest) -> AnalyticalBacktestResult:
        self.requests.append(request)
        return cast(
            AnalyticalBacktestResult,
            _JsonResult(
                {
                    "schema_version": "analytical-backtest-result-v1",
                    "asset_id": request.asset_id,
                    "rule": {"rule_id": request.rule_id},
                    "evaluations": [],
                    "total_available_cuts": 0,
                }
            ),
        )


class _FakeApplication:
    def read_dependency_signature(self, query, *, location):
        payload = query.model_dump_json()
        return ReadDependencySignature(
            workspace_id=UUID("00000000-0000-4000-8000-000000000047"),
            code_version="test",
            contract_version="test",
            catalog_version="0" * 64,
            endpoint=query.endpoint,
            arguments_digest=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
            known_at=query.known_at,
            asset_ids=query.asset_ids,
            semantic_selection=query.family.value,
            dependencies=(
                ReadDependency(
                    kind=ReadDependencyKind.CATALOG,
                    dependency_id="test",
                    content_sha256="1" * 64,
                ),
            ),
        )

    def read_composite_dependency_signature(self, queries, *, location):
        payload = "|".join(query.model_dump_json() for query in queries)
        return ReadDependencySignature(
            workspace_id=UUID("00000000-0000-4000-8000-000000000047"),
            code_version="test",
            contract_version="test",
            catalog_version="0" * 64,
            endpoint=queries[0].endpoint,
            arguments_digest=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
            known_at=queries[0].known_at,
            asset_ids=tuple(
                sorted({asset_id for query in queries for asset_id in query.asset_ids})
            ),
            semantic_selection=" | ".join(query.family.value for query in queries),
            dependencies=(
                ReadDependency(
                    kind=ReadDependencyKind.CATALOG,
                    dependency_id="test",
                    content_sha256="1" * 64,
                ),
            ),
        )

    def __init__(self) -> None:
        self.requests: list[ConsolidatedDiagnosticRequest] = []
        self.locations: list[StorageLocationRequest] = []
        self.listed_company_report_requests: list[ListedCompanyReportRequest] = []
        self.listed_company_report_locations: list[StorageLocationRequest] = []
        self.crypto_chart_requests: list[CryptoSpotDailyMarketChartRequest] = []
        self.crypto_chart_locations: list[StorageLocationRequest] = []
        self.btc_intraday_chart_requests: list[CryptoSpotIntradayChartRequest] = []
        self.btc_intraday_chart_locations: list[StorageLocationRequest] = []
        self.btc_intraday_refresh_requests: list[CryptoSpotIntradayRefreshRequest] = []
        self.btc_intraday_refresh_locations: list[StorageLocationRequest] = []
        self.crypto_refresh_requests: list[CryptoSpotDailyRefreshRequest] = []
        self.crypto_refresh_locations: list[StorageLocationRequest] = []
        self.listed_chart_requests: list[tuple[str, AaplMarketChartRequest]] = []
        self.listed_chart_locations: list[StorageLocationRequest] = []
        self.listed_refresh_requests: list[ListedMarketRefreshRequest] = []
        self.listed_refresh_locations: list[StorageLocationRequest] = []
        self.trend_requests: list[AaplFundamentalTrendRequest] = []
        self.trend_asset_ids: list[str] = []
        self.trend_locations: list[StorageLocationRequest] = []
        self.research_requests: list[AaplFundamentalResearchRequest] = []
        self.research_asset_ids: list[str] = []
        self.research_locations: list[StorageLocationRequest] = []
        self.research_history_requests: list[AaplFundamentalResearchRequest] = []
        self.research_history_asset_ids: list[str] = []
        self.research_history_locations: list[StorageLocationRequest] = []
        self.annual_horizon_requests: list[FundamentalAnnualHorizonsRequest] = []
        self.annual_horizon_asset_ids: list[str] = []
        self.annual_horizon_locations: list[StorageLocationRequest] = []
        self.analysis_requests: list[AaplFundamentalResearchRequest] = []
        self.analysis_asset_ids: list[str] = []
        self.analysis_locations: list[StorageLocationRequest] = []
        self.fundamental_refresh_requests: list[SecIssuerFundamentalRefreshRequest] = []
        self.fundamental_refresh_locations: list[StorageLocationRequest] = []
        self.fundamental_refresh_identities: list[SecEdgarIdentity] = []
        self.primary_document_refresh_requests: list[SecPrimaryDocumentRefreshRequest] = []
        self.primary_document_refresh_locations: list[StorageLocationRequest] = []
        self.primary_document_refresh_identities: list[SecEdgarIdentity] = []
        self.declared_activity_refresh_requests: list[SecDeclaredActivityRefreshRequest] = []
        self.declared_activity_refresh_locations: list[StorageLocationRequest] = []
        self.declared_activity_refresh_identities: list[SecEdgarIdentity] = []
        self.bvl_refresh_requests: list[BvlRegistryRefreshRequest] = []
        self.bvl_refresh_locations: list[StorageLocationRequest] = []
        self.valuation_requests: list[CorporateValuationRequest] = []
        self.valuation_locations: list[StorageLocationRequest] = []
        self.valuation_filing_queries: list[CorporateValuationFilingQuery] = []
        self.valuation_filing_locations: list[StorageLocationRequest] = []
        self.selected_filing_requests: list[CorporateValuationSelectedFilingRequest] = []
        self.selected_filing_locations: list[StorageLocationRequest] = []
        self.valuation_history_requests: list[CorporateValuationHistoryRequest] = []
        self.valuation_history_locations: list[StorageLocationRequest] = []
        self.crypto_derivatives_requests: list[CryptoDerivativesQueryRequest] = []
        self.crypto_derivatives_locations: list[StorageLocationRequest] = []
        self.comparison_requests: list[MarketComparisonRequest] = []
        self.comparison_locations: list[StorageLocationRequest] = []
        self.daily_pattern_requests: list[DailyMarketPatternsRequest] = []
        self.daily_pattern_locations: list[StorageLocationRequest] = []
        self.sec_document_timeline_queries: list[SecDocumentTimelineQuery] = []
        self.sec_document_timeline_locations: list[StorageLocationRequest] = []
        self.sec_document_timeline_result: SecDocumentTimelineResult | None = None
        self.declared_activity_requests: list[tuple[str, UTCDateTime]] = []
        self.declared_activity_locations: list[StorageLocationRequest] = []
        self.declared_activity_result: DeclaredActivityQueryResult | None = None
        self.institutional_observation_queries: list[InstitutionalObservationQuery] = []
        self.institutional_observation_locations: list[StorageLocationRequest] = []
        self.institutional_observation_result: InstitutionalObservationQueryResult | None = None
        self.institutional_observation_summary_queries: list[InstitutionalObservationQuery] = []
        self.institutional_observation_summary_locations: list[StorageLocationRequest] = []
        self.institutional_observation_summary_result: (
            InstitutionalObservationSummaryQueryResult | None
        ) = None
        self.universe_coverage_requests: list[UniverseCoverageRequest] = []
        self.universe_coverage_locations: list[StorageLocationRequest] = []
        self.universe_coverage_result: UniverseCoverageResult | None = None
        self.universe_activity_requests: list[CazatiburonesUniverseActivityRequest] = []
        self.universe_activity_locations: list[StorageLocationRequest] = []
        self.universe_activity_result: CazatiburonesUniverseActivityResult | None = None

    def list_market_assets(self) -> MarketAssetUniverse:
        return InvestmentAnalystApplication.create_default().list_market_assets()

    def query_aapl_diagnostics(
        self,
        request: ConsolidatedDiagnosticRequest,
        *,
        location: StorageLocationRequest,
    ) -> AaplDailyDiagnosticReport:
        self.requests.append(request)
        self.locations.append(location)
        return cast(
            AaplDailyDiagnosticReport,
            _JsonResult({"schema_version": "aapl-daily-diagnostic-report-v1"}),
        )

    def query_listed_company_diagnostics(
        self,
        request: ListedCompanyReportRequest,
        *,
        location: StorageLocationRequest,
    ) -> ListedCompanyDiagnosticReport:
        self.listed_company_report_requests.append(request)
        self.listed_company_report_locations.append(location)
        return cast(
            ListedCompanyDiagnosticReport,
            _JsonResult(
                {
                    "schema_version": "listed-company-diagnostic-report-v1",
                    "asset": {"asset_id": request.asset_id, "symbol": "AMD"},
                    "query": request.model_dump(mode="json"),
                    "status": "unavailable",
                    "market": {"status": "not_found"},
                    "fundamental": {"status": "not_found"},
                    "traceability": {"verified": True},
                    "limitations": [],
                }
            ),
        )

    def query_corporate_valuation(
        self,
        request: CorporateValuationRequest,
        *,
        location: StorageLocationRequest,
    ) -> CorporateValuationSnapshot:
        self.valuation_requests.append(request)
        self.valuation_locations.append(location)
        return cast(
            CorporateValuationSnapshot,
            _JsonResult(
                {
                    "schema_version": "corporate-valuation-snapshot-v1",
                    "asset_id": request.asset_id,
                    "request": request.model_dump(mode="json"),
                    "status": (
                        "not_applicable" if request.asset_id == "crypto:btc-usd" else "partial"
                    ),
                    "metrics": [],
                }
            ),
        )

    def query_corporate_valuation_filings(
        self,
        query: CorporateValuationFilingQuery,
        *,
        location: StorageLocationRequest,
    ) -> CorporateValuationFilingOptions:
        self.valuation_filing_queries.append(query)
        self.valuation_filing_locations.append(location)
        option = CorporateValuationFilingOption(
            selector=CorporateValuationFilingSelector(
                annual_period_end=date(2024, 12, 31),
                filing_accession_number="0001193125-25-000001",
                filing_accepted_at=datetime(2025, 2, 15, 16, tzinfo=UTC),
                filing_form="20-F",
                fiscal_year="2024",
                fiscal_period="FY",
            ),
            available_field_roles=("net_income", "revenue", "shares_outstanding"),
            taxonomies=("us-gaap",),
        )
        return CorporateValuationFilingOptions(
            request=query,
            total=1,
            offset=query.offset,
            limit=query.limit,
            returned=1,
            options=(option,),
            limitations=("Ejercicio anual elegido explícitamente.",),
        )

    def query_corporate_valuation_selected_filing(
        self,
        request: CorporateValuationSelectedFilingRequest,
        *,
        location: StorageLocationRequest,
    ) -> CorporateValuationSelectedFilingSnapshot:
        self.selected_filing_requests.append(request)
        self.selected_filing_locations.append(location)
        return cast(
            CorporateValuationSelectedFilingSnapshot,
            _JsonResult(
                {
                    "schema_version": "corporate-valuation-selected-filing-snapshot-v1",
                    "asset_id": request.asset_id,
                    "request": request.model_dump(mode="json"),
                    "status": "not_evaluable",
                    "metrics": [],
                }
            ),
        )

    def query_corporate_valuation_history(
        self,
        request: CorporateValuationHistoryRequest,
        *,
        location: StorageLocationRequest,
    ) -> CorporateValuationHistory:
        self.valuation_history_requests.append(request)
        self.valuation_history_locations.append(location)
        return CorporateValuationHistory(
            request=request,
            series=(),
            coverage=CorporateValuationHistoryCoverage(
                candidate_results=0,
                superseded_revisions=0,
                returned_points=0,
                returned_series=0,
                truncated=False,
            ),
        )

    def query_corporate_valuation_history_rule(
        self,
        request: CorporateValuationHistoryRuleRequest,
        *,
        location: StorageLocationRequest,
    ) -> CorporateValuationHistoryRuleEvaluation:
        return CorporateValuationHistoryRuleEvaluation(
            request=request,
            status="not_evaluable",
            result_id=UUID(int=123),
            current_point=None,
            empirical_percentile=None,
            lower_count=0,
            equal_count=0,
            greater_count=0,
            coverage=CorporateValuationHistoryRuleCoverage(
                candidate_results=0,
                superseded_revisions=0,
                prior_points=0,
                required_prior_points=request.rule.minimum_prior_points,
            ),
            limitations=request.rule.limitations,
        )

    def query_market_comparison(
        self,
        request: MarketComparisonRequest,
        *,
        location: StorageLocationRequest,
    ) -> MarketMultiAssetComparisonResult:
        self.comparison_requests.append(request)
        self.comparison_locations.append(location)
        return cast(
            MarketMultiAssetComparisonResult,
            _JsonResult(
                {
                    "schema_version": "market-multi-asset-comparison-v1",
                    "benchmark_id": request.benchmark_id,
                    "asset_ids": list(request.canonical_asset_ids),
                    "known_at": request.known_at.isoformat(),
                    "traceability_verified": True,
                }
            ),
        )

    def query_daily_market_patterns(
        self,
        request: DailyMarketPatternsRequest,
        *,
        location: StorageLocationRequest,
    ) -> DailyMarketPatternsResult:
        self.daily_pattern_requests.append(request)
        self.daily_pattern_locations.append(location)
        return cast(
            DailyMarketPatternsResult,
            _JsonResult(
                {
                    "schema_version": "daily-market-patterns-v1",
                    "algorithm_version": "daily-market-patterns-v1-decimal34",
                    "request": request.model_dump(mode="json"),
                    "asset_id": request.asset_id,
                    "source_id": "alpaca-market-data:iex:aapl:daily-bars:adjustment-all",
                    "currency": "USD",
                    "points": [],
                    "segments": [],
                    "events": [],
                    "coverage": {
                        "close_observations_read": 0,
                        "close_periods": 0,
                        "discarded_close_revisions": 0,
                        "point_count": 0,
                        "rsi_available_points": 0,
                        "rsi_missing_points": 0,
                        "macd_available_points": 0,
                        "macd_missing_points": 0,
                        "metric_periods_without_close": 0,
                        "segment_count": 0,
                        "event_count": 0,
                        "earliest_as_of": None,
                        "latest_as_of": None,
                        "maximum_evidence_available_at": None,
                    },
                    "limitations": ["Descriptive reconstruction at the requested cut."],
                }
            ),
        )

    def query_crypto_spot_daily_market_chart(
        self,
        request: CryptoSpotDailyMarketChartRequest,
        *,
        location: StorageLocationRequest,
    ) -> CryptoSpotDailyMarketChart:
        self.crypto_chart_requests.append(request)
        self.crypto_chart_locations.append(location)
        return cast(
            CryptoSpotDailyMarketChart,
            _JsonResult(
                {
                    "schema_version": "crypto-spot-daily-market-chart-v1",
                    "asset_id": request.asset_id,
                    "period": request.period.value,
                    "interval": request.interval.value,
                    "points": [],
                }
            ),
        )

    def query_crypto_derivatives(
        self,
        request: CryptoDerivativesQueryRequest,
        *,
        location: StorageLocationRequest,
    ) -> CryptoDerivativesQueryResult:
        self.crypto_derivatives_requests.append(request)
        self.crypto_derivatives_locations.append(location)
        return cast(
            CryptoDerivativesQueryResult,
            _JsonResult(
                {
                    "schema_version": "crypto-derivatives-query-result-v1",
                    "asset_id": request.asset_id,
                    "source_ids": ["deribit:btc"],
                    "known_at": request.known_at.isoformat(),
                    "metrics": [],
                    "diagnostic": {
                        "schema_version": "crypto-derivatives-diagnostic-v1",
                        "diagnostic_id": "00000000-0000-0000-0000-000000000001",
                        "asset_id": request.asset_id,
                        "source_ids": ["deribit:btc"],
                        "known_at": request.known_at.isoformat(),
                        "status": "insufficient_data",
                        "funding_direction": "unavailable",
                        "dvol_direction": "unavailable",
                        "funding_sum_168h": None,
                        "dvol_change_7d": None,
                        "latest_open_interest": None,
                        "latest_current_funding": None,
                        "latest_funding_8h": None,
                        "latest_spread_bps": None,
                        "observation_ids": [],
                        "metric_result_ids": [],
                        "missing_requirements": ["derivatives.funding.hourly"],
                        "limitations": ["fixture has no persisted derivatives evidence"],
                    },
                    "coverage": {
                        "requested_start": f"{request.start_date.isoformat()}T00:00:00+00:00",
                        "requested_end": f"{request.end_date.isoformat()}T00:00:00+00:00",
                        "known_at": request.known_at.isoformat(),
                        "funding_observation_count": 0,
                        "dvol_observation_count": 0,
                        "summary_snapshot_count": 0,
                        "metric_count": 0,
                    },
                    "raw_record_ids": [],
                    "traceability_verified": True,
                },
            ),
        )

    def query_listed_market_chart(
        self,
        request: AaplMarketChartRequest,
        *,
        asset_id: str,
        location: StorageLocationRequest,
    ) -> ListedMarketChart:
        self.listed_chart_requests.append((asset_id, request))
        self.listed_chart_locations.append(location)
        return cast(
            ListedMarketChart,
            _JsonResult(
                {
                    "schema_version": "listed-market-chart-v1",
                    "asset_id": asset_id,
                    "source_id": (
                        f"alpaca-market-data:iex:{asset_id.rsplit(':', 1)[-1]}:"
                        "daily-bars:adjustment-all"
                    ),
                    "volume_unit": "shares",
                    "period": request.period.value,
                    "interval": request.interval.value,
                    "points": [],
                }
            ),
        )

    def refresh_crypto_spot_daily(
        self,
        request: CryptoSpotDailyRefreshRequest,
        *,
        location: StorageLocationRequest,
    ) -> CryptoSpotDailyRefreshSummary:
        self.crypto_refresh_requests.append(request)
        self.crypto_refresh_locations.append(location)
        return cast(
            CryptoSpotDailyRefreshSummary,
            _JsonResult(
                {
                    "schema_version": "crypto-spot-daily-market-refresh-v1",
                    "asset_id": request.asset_id,
                    "effective_known_at": "2026-07-16T15:47:00+00:00",
                    "refresh_plan": {"mode": "incremental"},
                    "candles_received": 1,
                    "metric_results_created": 7,
                    "traceability_verified": True,
                }
            ),
        )

    def refresh_listed_market(
        self,
        request: ListedMarketRefreshRequest,
        *,
        location: StorageLocationRequest,
        alpaca_credentials: AlpacaCredentials,
    ) -> ListedMarketRefreshSummary:
        del alpaca_credentials
        self.listed_refresh_requests.append(request)
        self.listed_refresh_locations.append(location)
        return cast(
            ListedMarketRefreshSummary,
            _JsonResult(
                {
                    "schema_version": "listed-market-refresh-v1",
                    "asset_id": request.asset_id,
                    "effective_known_at": "2026-07-16T15:47:00+00:00",
                    "refresh_plan": {"mode": "incremental"},
                    "bars_received": 1,
                    "metric_results_created": 7,
                    "traceability_verified": True,
                }
            ),
        )

    def refresh_bvl_registry(
        self,
        request: BvlRegistryRefreshRequest,
        *,
        location: StorageLocationRequest,
    ) -> BvlRegistryRefreshSummary:
        self.bvl_refresh_requests.append(request)
        self.bvl_refresh_locations.append(location)
        return cast(
            BvlRegistryRefreshSummary,
            _JsonResult(
                {
                    "requested_asset_ids": list(request.asset_ids),
                    "assets": [],
                    "raw_records_created": 0,
                    "raw_records_reused": 0,
                    "traceability_verified": True,
                }
            ),
        )

    def query_btc_intraday_chart(
        self,
        request: CryptoSpotIntradayChartRequest,
        *,
        location: StorageLocationRequest,
    ) -> CryptoSpotIntradayChart:
        self.btc_intraday_chart_requests.append(request)
        self.btc_intraday_chart_locations.append(location)
        return cast(
            CryptoSpotIntradayChart,
            _JsonResult(
                {
                    "schema_version": "crypto-spot-intraday-chart-v1",
                    "asset_id": request.asset_id,
                    "source_id": "coinbase-exchange:btc-usd:minute-1-candles",
                    "known_at": request.known_at.isoformat(),
                    "start": request.query_start.isoformat(),
                    "end": request.query_end.isoformat(),
                    "lookback_hours": 24,
                    "interval": request.interval.value,
                    "bars": [],
                    "source_bar_count": 0,
                    "complete_interval_count": 0,
                    "incomplete_interval_count": 0,
                    "traceability_verified": True,
                }
            ),
        )

    def refresh_btc_intraday(
        self,
        request: CryptoSpotIntradayRefreshRequest,
        *,
        location: StorageLocationRequest,
    ) -> CryptoSpotIntradayRefreshSummary:
        self.btc_intraday_refresh_requests.append(request)
        self.btc_intraday_refresh_locations.append(location)
        return cast(
            CryptoSpotIntradayRefreshSummary,
            _JsonResult(
                {
                    "schema_version": "crypto-spot-intraday-refresh-v1",
                    "asset_id": request.asset_id,
                    "source_id": "coinbase-exchange:btc-usd:minute-1-candles",
                    "requested_start": "2026-07-15T15:46:00+00:00",
                    "requested_end": "2026-07-16T15:46:00+00:00",
                    "retrieved_at": "2026-07-16T15:47:00+00:00",
                    "request_count": 5,
                    "candles_received": 1_440,
                    "raw_records_created": 1_440,
                    "raw_records_reused": 0,
                    "observations_created": 7_200,
                    "observations_reused": 0,
                    "missing_intervals": [],
                    "earliest_candle": "2026-07-15T15:46:00+00:00",
                    "latest_candle": "2026-07-16T15:45:00+00:00",
                    "traceability_verified": True,
                }
            ),
        )

    def query_sec_fundamental_trend(
        self,
        request: AaplFundamentalTrendRequest,
        *,
        asset_id: str,
        location: StorageLocationRequest,
    ) -> AaplFundamentalTrend:
        self.trend_requests.append(request)
        self.trend_asset_ids.append(asset_id)
        self.trend_locations.append(location)
        return cast(
            AaplFundamentalTrend,
            _JsonResult(
                {
                    "schema_version": (
                        "aapl-fundamental-trend-v1"
                        if asset_id == "equity:us:aapl"
                        else "sec-fundamental-trend-v2"
                    ),
                    "asset_id": asset_id,
                    "frequency": request.frequency.value,
                    "period_limit": request.period_limit,
                    "periods": [],
                }
            ),
        )

    def query_sec_fundamental_research(
        self,
        request: AaplFundamentalResearchRequest,
        *,
        asset_id: str,
        location: StorageLocationRequest,
    ) -> AaplFundamentalResearchResult:
        self.research_requests.append(request)
        self.research_asset_ids.append(asset_id)
        self.research_locations.append(location)
        return cast(
            AaplFundamentalResearchResult,
            _JsonResult(
                {
                    "schema_version": (
                        "aapl-fundamental-research-v2"
                        if asset_id == "equity:us:aapl"
                        else "sec-fundamental-research-v3"
                    ),
                    "asset_id": asset_id,
                    "frequency": request.frequency.value,
                    "period_limit": request.limit,
                    "periods": [],
                }
            ),
        )

    def query_sec_fundamental_research_history(
        self,
        request: AaplFundamentalResearchRequest,
        *,
        asset_id: str,
        location: StorageLocationRequest,
    ) -> AaplFundamentalResearchHistoryResult:
        self.research_history_requests.append(request)
        self.research_history_asset_ids.append(asset_id)
        self.research_history_locations.append(location)
        return cast(
            AaplFundamentalResearchHistoryResult,
            _JsonResult(
                {
                    "schema_version": (
                        "aapl-fundamental-research-history-v2"
                        if asset_id == "equity:us:aapl"
                        else "sec-fundamental-research-history-v3"
                    ),
                    "asset_id": asset_id,
                    "request": {
                        "frequency": request.frequency.value,
                        "limit": request.limit,
                    },
                    "research": {
                        "schema_version": (
                            "aapl-fundamental-research-v2"
                            if asset_id == "equity:us:aapl"
                            else "sec-fundamental-research-v3"
                        )
                    },
                    "series": [],
                }
            ),
        )

    def query_sec_fundamental_annual_horizons(
        self,
        request: FundamentalAnnualHorizonsRequest,
        *,
        asset_id: str,
        location: StorageLocationRequest,
    ) -> FundamentalAnnualHorizonsResult:
        self.annual_horizon_requests.append(request)
        self.annual_horizon_asset_ids.append(asset_id)
        self.annual_horizon_locations.append(location)
        return cast(
            FundamentalAnnualHorizonsResult,
            _JsonResult(
                {
                    "schema_version": "fundamental-annual-horizons-result-v1",
                    "asset_id": asset_id,
                    "source_id": "sec-edgar:fixture:companyfacts",
                    "request": request.model_dump(mode="json"),
                    "algorithm_version": "fundamental-fixed-annual-horizons-v1",
                    "series": [],
                    "coverage": {
                        "observations_examined": 0,
                        "observations_eligible": 0,
                        "observations_selected": 0,
                        "observations_superseded": 0,
                        "source_periods": 0,
                        "series_returned": len(request.metric_keys),
                        "points_returned": 0,
                        "horizon_rows_returned": len(request.metric_keys) * len(request.horizons),
                        "complete_horizons": 0,
                        "incomplete_horizons": len(request.metric_keys) * len(request.horizons),
                        "skipped_counts": {},
                    },
                    "traceability_verified": True,
                    "limitations": [],
                }
            ),
        )

    def query_sec_fundamental_analysis(
        self,
        request: AaplFundamentalResearchRequest,
        *,
        asset_id: str,
        location: StorageLocationRequest,
    ) -> AaplFundamentalAnalysisResult:
        self.analysis_requests.append(request)
        self.analysis_asset_ids.append(asset_id)
        self.analysis_locations.append(location)
        return cast(
            AaplFundamentalAnalysisResult,
            _JsonResult(
                {
                    "schema_version": (
                        "aapl-fundamental-analysis-v1"
                        if asset_id == "equity:us:aapl"
                        else "sec-fundamental-analysis-v2"
                    ),
                    "asset_id": asset_id,
                    "request": {
                        "frequency": request.frequency.value,
                        "limit": request.limit,
                    },
                    "history": {
                        "schema_version": (
                            "aapl-fundamental-research-history-v2"
                            if asset_id == "equity:us:aapl"
                            else "sec-fundamental-research-history-v3"
                        ),
                        "research": {
                            "schema_version": (
                                "aapl-fundamental-research-v2"
                                if asset_id == "equity:us:aapl"
                                else "sec-fundamental-research-v3"
                            )
                        },
                        "series": [],
                    },
                    "classification": {"status": "insufficient_evidence"},
                    "sections": [],
                }
            ),
        )

    def refresh_sec_fundamentals(
        self,
        request: SecIssuerFundamentalRefreshRequest,
        *,
        location: StorageLocationRequest,
        sec_identity: SecEdgarIdentity,
    ) -> SecIssuerFundamentalRefreshSummary:
        self.fundamental_refresh_requests.append(request)
        self.fundamental_refresh_locations.append(location)
        self.fundamental_refresh_identities.append(sec_identity)
        return cast(
            SecIssuerFundamentalRefreshSummary,
            _JsonResult(
                {
                    "schema_version": "sec-issuer-fundamental-refresh-v1",
                    "asset_id": request.asset_id,
                    "effective_known_at": (
                        request.requested_known_at.isoformat()
                        if request.requested_known_at is not None
                        else "2026-07-16T15:47:00+00:00"
                    ),
                    "metric_results_created": 3,
                    "diagnostics_created": 1,
                    "traceability_verified": True,
                }
            ),
        )

    def refresh_sec_primary_documents(
        self,
        request: SecPrimaryDocumentRefreshRequest,
        *,
        location: StorageLocationRequest,
        sec_identity: SecEdgarIdentity,
    ) -> SecPrimaryDocumentRefreshSummary:
        self.primary_document_refresh_requests.append(request)
        self.primary_document_refresh_locations.append(location)
        self.primary_document_refresh_identities.append(sec_identity)
        return cast(
            SecPrimaryDocumentRefreshSummary,
            _JsonResult(
                {
                    "schema_version": "sec-primary-document-refresh-v1",
                    "asset_id": request.asset_id,
                    "submissions_checked_at": "2026-07-16T15:47:00+00:00",
                    "coverage_complete": True,
                    "traceability_verified": True,
                }
            ),
        )

    def refresh_sec_declared_activity(
        self,
        request: SecDeclaredActivityRefreshRequest,
        *,
        location: StorageLocationRequest,
        sec_identity: SecEdgarIdentity,
    ) -> SecDeclaredActivityRefreshSummary:
        self.declared_activity_refresh_requests.append(request)
        self.declared_activity_refresh_locations.append(location)
        self.declared_activity_refresh_identities.append(sec_identity)
        return cast(
            SecDeclaredActivityRefreshSummary,
            _JsonResult(
                {
                    "schema_version": "sec-declared-activity-refresh-v1",
                    "asset_id": request.asset_id,
                    "submissions_checked_at": "2026-07-16T15:47:00+00:00",
                    "coverage_complete": True,
                    "traceability_verified": True,
                }
            ),
        )

    def query_sec_document_timeline(
        self,
        query: SecDocumentTimelineQuery,
        *,
        location: StorageLocationRequest,
    ) -> SecDocumentTimelineResult:
        self.sec_document_timeline_queries.append(query)
        self.sec_document_timeline_locations.append(location)
        if self.sec_document_timeline_result is not None:
            return self.sec_document_timeline_result
        return SecDocumentTimelineResult(
            state="missing",
            known_at=query.known_at,
            entries=(),
            matched_count=0,
            returned_count=0,
            legacy_records_excluded=0,
            truncated=False,
        )

    def query_universe_coverage(
        self,
        request: UniverseCoverageRequest,
        *,
        location: StorageLocationRequest,
    ) -> UniverseCoverageResult:
        self.universe_coverage_requests.append(request)
        self.universe_coverage_locations.append(location)
        if self.universe_coverage_result is not None:
            return self.universe_coverage_result
        return UniverseCoverageResult(
            catalog_version=1,
            catalog_sha256="0" * 64,
            request=request,
            assets=(),
        )

    def query_cazatiburones_declared_activity(
        self,
        *,
        asset_id: str,
        known_at: UTCDateTime,
        location: StorageLocationRequest,
    ) -> DeclaredActivityQueryResult:
        self.declared_activity_requests.append((asset_id, known_at))
        self.declared_activity_locations.append(location)
        if self.declared_activity_result is not None:
            return self.declared_activity_result
        return DeclaredActivityQueryResult(
            asset_id=asset_id,
            known_at=known_at,
            insider_features=(),
            beneficial_features=(),
            total_statements=0,
            truncated=False,
        )

    def query_cazatiburones_universe_activity(
        self,
        request: CazatiburonesUniverseActivityRequest,
        *,
        location: StorageLocationRequest,
    ) -> CazatiburonesUniverseActivityResult:
        self.universe_activity_requests.append(request)
        self.universe_activity_locations.append(location)
        if "equity:us:unknown" in request.asset_ids:
            raise ValueError("asset is not configured in the catalog")
        if self.universe_activity_result is not None:
            return self.universe_activity_result.model_copy(update={"request": request})
        return _sample_universe_activity_result(request)

    def query_cazatiburones_institutional_observations(
        self,
        query: InstitutionalObservationQuery,
        *,
        location: StorageLocationRequest,
    ) -> InstitutionalObservationQueryResult:
        self.institutional_observation_queries.append(query)
        self.institutional_observation_locations.append(location)
        if self.institutional_observation_result is not None:
            return self.institutional_observation_result
        return InstitutionalObservationQueryResult(
            observations=(),
            total_matching=0,
            truncated=False,
        )

    def query_cazatiburones_institutional_observation_summary(
        self,
        query: InstitutionalObservationQuery,
        *,
        location: StorageLocationRequest,
    ) -> InstitutionalObservationSummaryQueryResult:
        self.institutional_observation_summary_queries.append(query)
        self.institutional_observation_summary_locations.append(location)
        if self.institutional_observation_summary_result is not None:
            return self.institutional_observation_summary_result
        return InstitutionalObservationSummaryQueryResult(
            observations=(),
            total_matching=0,
            truncated=False,
        )


class _ConcurrentReadApplication(_FakeApplication):
    """Exercise real read-only storage opening from loopback request threads."""

    def __init__(self, paths: StoragePaths) -> None:
        super().__init__()
        self._paths = paths

    def _read_committed_schema(self) -> None:
        with DuckDBStore(self._paths, read_only=True) as store:
            assert store.connection.execute(
                "SELECT metadata_value FROM storage_metadata WHERE metadata_key = 'schema_version'"
            ).fetchone() == ("1",)

    def query_listed_market_chart(
        self,
        request: AaplMarketChartRequest,
        *,
        asset_id: str,
        location: StorageLocationRequest,
    ) -> ListedMarketChart:
        self._read_committed_schema()
        return super().query_listed_market_chart(
            request,
            asset_id=asset_id,
            location=location,
        )

    def query_sec_fundamental_trend(
        self,
        request: AaplFundamentalTrendRequest,
        *,
        asset_id: str,
        location: StorageLocationRequest,
    ) -> AaplFundamentalTrend:
        self._read_committed_schema()
        return super().query_sec_fundamental_trend(
            request,
            asset_id=asset_id,
            location=location,
        )


def test_primary_document_refresh_uses_controller_writer_without_http_route(tmp_path: Path) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )

    summary = controller.sec_primary_document_refresh_request(
        SecPrimaryDocumentRefreshRequest(asset_id="equity:us:aapl")
    )

    assert summary.to_json_dict()["schema_version"] == "sec-primary-document-refresh-v1"
    assert application.primary_document_refresh_requests == [
        SecPrimaryDocumentRefreshRequest(asset_id="equity:us:aapl")
    ]
    assert application.primary_document_refresh_locations == [
        StorageLocationRequest(workspace=tmp_path / "workspace")
    ]


def test_declared_activity_refresh_uses_controller_writer_and_invalidates_read_caches(
    tmp_path: Path,
) -> None:
    """The internal boundary runs under the writer mutex, drops activity reads, adds no route."""
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    coverage_request = UniverseCoverageRequest(
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
        market_start=date(2026, 1, 1),
        market_end=date(2026, 7, 15),
        fundamental_start=date(2020, 1, 1),
        fundamental_end=date(2026, 7, 15),
    )
    activity_request = CazatiburonesUniverseActivityRequest(
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
    )
    controller.coverage_request(coverage_request)
    controller.cazatiburones_universe_activity_request(activity_request)
    assert len(application.universe_coverage_requests) == 1
    assert len(application.universe_activity_requests) == 1

    summary = controller.sec_declared_activity_refresh_request(
        SecDeclaredActivityRefreshRequest(asset_id="equity:us:aapl")
    )

    assert summary.to_json_dict()["schema_version"] == "sec-declared-activity-refresh-v1"
    assert application.declared_activity_refresh_requests == [
        SecDeclaredActivityRefreshRequest(asset_id="equity:us:aapl")
    ]
    assert application.declared_activity_refresh_locations == [
        StorageLocationRequest(workspace=tmp_path / "workspace")
    ]
    controller.coverage_request(coverage_request)
    controller.cazatiburones_universe_activity_request(activity_request)
    assert len(application.universe_coverage_requests) == 2
    assert len(application.universe_activity_requests) == 2
    with _server(AaplLocalWebApplication(controller, None)) as (_, root):
        status, _, _ = _json_request(Request(f"{root}/api/declared-activity-refresh"))
    assert status == 404


def test_loopback_reads_remain_available_while_a_local_writer_is_active(tmp_path: Path) -> None:
    paths = StoragePaths.from_root(tmp_path / "storage")
    writer = DuckDBStore(paths).open()
    writer.connection.execute("BEGIN TRANSACTION")
    application = _ConcurrentReadApplication(paths)
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    try:
        with _server(AaplLocalWebApplication(controller, None)) as (_, root):
            chart_status, chart, _ = _json_request(
                Request(
                    f"{root}/api/market-chart?asset_id=equity%3Aus%3Aaapl&"
                    "known_at=2026-07-16T15%3A46%3A09Z"
                )
            )
            trend_status, trend, _ = _json_request(
                Request(
                    f"{root}/api/fundamental-trend?asset_id=equity%3Aus%3Aaapl&"
                    "known_at=2026-07-16T15%3A46%3A09Z&frequency=quarterly"
                )
            )
    finally:
        writer.connection.execute("ROLLBACK")
        writer.close()

    assert chart_status == 200
    assert chart["schema_version"] == "listed-market-chart-v1"
    assert chart["asset_id"] == "equity:us:aapl"
    assert trend_status == 200
    assert trend["schema_version"] == "aapl-fundamental-trend-v1"
    assert len(application.listed_chart_requests) == 1
    assert len(application.trend_requests) == 1


def test_valuation_api_is_versioned_read_only_and_allows_non_applicable_assets(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        common = {
            "known_at": "2026-07-16T15:46:09Z",
            "valuation_date": "2026-07-15",
            "basis": "latest_annual",
        }
        status, payload, _ = _json_request(
            Request(
                f"{root}/api/v1/valuation?{urlencode({'asset_id': 'equity:us:aapl', **common})}"
            )
        )
        cached_status, cached_payload, _ = _json_request(
            Request(
                f"{root}/api/v1/valuation?{urlencode({'asset_id': 'equity:us:aapl', **common})}"
            )
        )
        btc_status, btc_payload, _ = _json_request(
            Request(
                f"{root}/api/v1/valuation?{urlencode({'asset_id': 'crypto:btc-usd', **common})}"
            )
        )
        invalid_status, invalid, _ = _json_request(
            Request(
                f"{root}/api/v1/valuation?"
                f"{urlencode({'asset_id': 'equity:us:aapl', 'unknown': 'x', **common})}"
            )
        )
        missing_status, missing, _ = _json_request(
            Request(
                f"{root}/api/v1/valuation?{urlencode({'asset_id': 'equity:us:missing', **common})}"
            )
        )

    assert status == 200
    assert payload["schema_version"] == "corporate-valuation-snapshot-v1"
    assert payload["request"]["basis"] == "latest_annual"
    assert cached_status == 200
    assert cached_payload == payload
    assert btc_status == 200
    assert btc_payload["status"] == "not_applicable"
    assert invalid_status == 400
    assert invalid["error"]["code"] == "invalid_request"
    assert missing_status == 400
    assert missing["error"]["code"] == "invalid_request"
    assert application.valuation_requests[0].valuation_date == date(2026, 7, 15)
    assert application.valuation_locations == [
        StorageLocationRequest(workspace=tmp_path / "workspace"),
        StorageLocationRequest(workspace=tmp_path / "workspace"),
    ]


def test_valuation_filings_api_is_bounded_versioned_and_read_only(tmp_path: Path) -> None:
    application = _FakeApplication()
    workspace = tmp_path / "workspace"
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=workspace,
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        common = {
            "asset_id": "equity:us:aapl",
            "known_at": "2026-05-01T20:00:00Z",
            "valuation_date": "2026-04-17",
            "start_date": "2024-01-01",
            "end_date": "2026-12-31",
            "limit": "50",
        }
        status, payload, _ = _json_request(
            Request(f"{root}/api/v1/valuation/filings?{urlencode(common)}")
        )
        invalid_status, invalid, _ = _json_request(
            Request(f"{root}/api/v1/valuation/filings?{urlencode({**common, 'unknown': 'x'})}")
        )
        inverted_status, inverted, _ = _json_request(
            Request(
                f"{root}/api/v1/valuation/filings?"
                f"{urlencode({**common, 'start_date': '2026-01-01', 'end_date': '2024-01-01'})}"
            )
        )
        over_status, over, _ = _json_request(
            Request(f"{root}/api/v1/valuation/filings?{urlencode({**common, 'limit': '201'})}")
        )
        missing_status, missing, _ = _json_request(
            Request(
                f"{root}/api/v1/valuation/filings?"
                f"{urlencode({**common, 'asset_id': 'equity:us:missing'})}"
            )
        )

    assert status == 200
    assert payload["schema_version"] == "corporate-valuation-filing-options-v1"
    assert payload["total"] == 1
    assert payload["returned"] == 1
    assert payload["options"][0]["selector"]["fiscal_year"] == "2024"
    assert invalid_status == inverted_status == over_status == missing_status == 400
    assert (
        invalid["error"]["code"]
        == inverted["error"]["code"]
        == over["error"]["code"]
        == missing["error"]["code"]
        == "invalid_request"
    )
    assert application.valuation_filing_queries[0].start_date == date(2024, 1, 1)
    assert application.valuation_filing_queries[0].limit == 50
    assert application.valuation_filing_locations == [StorageLocationRequest(workspace=workspace)]


def test_valuation_selected_filing_api_requires_the_complete_selector(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    workspace = tmp_path / "workspace"
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=workspace,
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    selector = {
        "annual_period_end": "2024-12-31",
        "filing_accession_number": "0001193125-25-000001",
        "filing_accepted_at": "2025-02-15T16:00:00Z",
        "filing_form": "20-F",
        "fiscal_year": "2024",
        "fiscal_period": "FY",
    }
    parameters = {
        "asset_id": "equity:us:aapl",
        "known_at": "2026-05-01T20:00:00Z",
        "valuation_date": "2026-04-17",
        "basis": "selected_annual_filing",
        **selector,
    }

    with _server(web) as (_, root):
        status, payload, _ = _json_request(
            Request(f"{root}/api/v1/valuation?{urlencode(parameters)}")
        )
        partial = dict(parameters)
        partial.pop("fiscal_period")
        partial_status, partial_payload, _ = _json_request(
            Request(f"{root}/api/v1/valuation?{urlencode(partial)}")
        )
        mixed_status, mixed, _ = _json_request(
            Request(
                f"{root}/api/v1/valuation?{urlencode({**parameters, 'basis': 'latest_annual'})}"
            )
        )
        unknown_basis_status, unknown_basis, _ = _json_request(
            Request(f"{root}/api/v1/valuation?{urlencode({**parameters, 'basis': 'forward'})}")
        )
        impossible_status, impossible, _ = _json_request(
            Request(
                f"{root}/api/v1/valuation?"
                f"{urlencode({**parameters, 'known_at': '2025-02-15T15:00:00Z'})}"
            )
        )

    assert status == 200
    assert payload["schema_version"] == "corporate-valuation-selected-filing-snapshot-v1"
    assert payload["request"]["basis"] == "selected_annual_filing"
    assert len(application.selected_filing_requests) == 1
    request = application.selected_filing_requests[0]
    assert request.annual_period_end == date(2024, 12, 31)
    assert request.filing_accepted_at == datetime(2025, 2, 15, 16, tzinfo=UTC)
    assert request.selector().fiscal_period == "FY"
    assert application.selected_filing_locations == [StorageLocationRequest(workspace=workspace)]
    assert partial_status == mixed_status == unknown_basis_status == impossible_status == 400
    assert (
        partial_payload["error"]["code"]
        == mixed["error"]["code"]
        == unknown_basis["error"]["code"]
        == impossible["error"]["code"]
        == "invalid_request"
    )


def test_valuation_history_api_is_bounded_versioned_and_read_only(tmp_path: Path) -> None:
    application = _FakeApplication()
    workspace = tmp_path / "workspace"
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=workspace,
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        common = {
            "asset_id": "equity:us:aapl",
            "known_at": "2026-07-16T15:46:09Z",
            "start_date": "2026-07-01",
            "end_date": "2026-07-15",
            "basis": "latest_annual",
            "limit": "250",
        }
        status, payload, _ = _json_request(
            Request(f"{root}/api/v1/valuation-history?{urlencode(common)}")
        )
        invalid_status, invalid, _ = _json_request(
            Request(f"{root}/api/v1/valuation-history?{urlencode({**common, 'unknown': 'x'})}")
        )
        inverted_status, inverted, _ = _json_request(
            Request(
                f"{root}/api/v1/valuation-history?{
                    urlencode(
                        {
                            **common,
                            'start_date': '2026-07-16',
                        }
                    )
                }"
            )
        )

    assert status == 200
    assert payload["schema_version"] == "corporate-valuation-history-v1"
    assert payload["request"]["limit"] == 250
    assert invalid_status == inverted_status == 400
    assert invalid["error"]["code"] == inverted["error"]["code"] == "invalid_request"
    assert application.valuation_history_requests[0].start_date == date(2026, 7, 1)
    assert application.valuation_history_locations == [StorageLocationRequest(workspace=workspace)]


def test_valuation_history_rule_api_is_bounded_and_provider_free(tmp_path: Path) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    with _server(AaplLocalWebApplication(controller, None)) as (_, root):
        parameters = {
            "asset_id": "equity:us:aapl",
            "known_at": "2026-07-16T15:46:09Z",
            "start_date": "2026-07-01",
            "end_date": "2026-07-15",
            "basis": "latest_annual",
            "rule_id": "r",
            "rule_version": "v1",
            "name": "Regla",
            "limitations": "Contexto.",
            "metric_key": "valuation.corporate.price_to_book",
            "operator": "at_or_below_empirical_percentile",
            "threshold": "0.50",
            "minimum_prior_points": "3",
        }
        status, payload, _ = _json_request(
            Request(f"{root}/api/v1/valuation-history-rule?{urlencode(parameters)}")
        )
        invalid_status, invalid, _ = _json_request(
            Request(
                f"{root}/api/v1/valuation-history-rule?{urlencode({**parameters, 'unknown': 'x'})}"
            )
        )
    assert status == 200
    assert payload["schema_version"] == "corporate-valuation-history-rule-evaluation-v1"
    assert payload["status"] == "not_evaluable"
    assert invalid_status == 400
    assert invalid["error"]["code"] == "invalid_request"


def test_valuation_api_redacts_unexpected_storage_details(tmp_path: Path) -> None:
    application = _FakeApplication()

    def fail_query(*args: object, **kwargs: object) -> CorporateValuationSnapshot:
        raise RuntimeError("simulated storage failure with SECRET-token")

    application.query_corporate_valuation = fail_query  # type: ignore[method-assign]
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    parameters = urlencode(
        {
            "asset_id": "equity:us:aapl",
            "known_at": "2026-07-16T15:46:09Z",
            "valuation_date": "2026-07-15",
        }
    )

    with _server(web) as (_, root):
        status, payload, _ = _json_request(Request(f"{root}/api/v1/valuation?{parameters}"))

    assert status == 500
    assert payload["error"]["code"] == "unexpected_error"
    assert "SECRET" not in json.dumps(payload)


def test_crypto_derivatives_api_is_catalog_authorized_point_in_time_and_read_only(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    workspace = tmp_path / "workspace"
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=workspace,
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    parameters = {
        "asset_id": "crypto:btc-usd",
        "start": "2026-07-01",
        "end": "2026-07-31",
        "known_at": "2026-08-01T12:00:00Z",
    }

    with _server(web) as (_, root):
        status, payload, _ = _json_request(
            Request(f"{root}/api/v1/crypto-derivatives?{urlencode(parameters)}")
        )
        repeated_status, repeated, _ = _json_request(
            Request(f"{root}/api/v1/crypto-derivatives?{urlencode(parameters)}&start=2026-07-02")
        )
        unknown_status, unknown, _ = _json_request(
            Request(f"{root}/api/v1/crypto-derivatives?{urlencode({**parameters, 'extra': 'x'})}")
        )
        noneligible_status, noneligible, _ = _json_request(
            Request(
                f"{root}/api/v1/crypto-derivatives?{
                    urlencode(
                        {
                            **parameters,
                            'asset_id': 'equity:us:aapl',
                        }
                    )
                }"
            )
        )
        naive_status, naive, _ = _json_request(
            Request(
                f"{root}/api/v1/crypto-derivatives?{
                    urlencode(
                        {
                            **parameters,
                            'known_at': '2026-08-01T12:00:00',
                        }
                    )
                }"
            )
        )
        invalid_date_status, invalid_date, _ = _json_request(
            Request(
                f"{root}/api/v1/crypto-derivatives?{urlencode({**parameters, 'start': '20260701'})}"
            )
        )
        post_status, post, _ = _json_request(
            Request(
                f"{root}/api/v1/crypto-derivatives?{urlencode(parameters)}",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )

    assert status == 200
    assert payload["schema_version"] == "crypto-derivatives-query-result-v1"
    assert payload["asset_id"] == "crypto:btc-usd"
    assert payload["diagnostic"]["missing_requirements"] == ["derivatives.funding.hourly"]
    assert repeated_status == 400 and repeated["error"]["code"] == "invalid_request"
    assert unknown_status == 400 and unknown["error"]["code"] == "invalid_request"
    assert noneligible_status == 400 and noneligible["error"]["code"] == "invalid_request"
    assert naive_status == 400 and naive["error"]["code"] == "invalid_request"
    assert invalid_date_status == 400 and invalid_date["error"]["code"] == "invalid_request"
    assert post_status == 404 and post["error"]["code"] == "not_found"
    assert len(application.crypto_derivatives_requests) == 1
    request = application.crypto_derivatives_requests[0]
    assert request.start_date == date(2026, 7, 1)
    assert request.end_date == date(2026, 7, 31)
    assert request.known_at == datetime(2026, 8, 1, 12, tzinfo=UTC)
    assert application.crypto_derivatives_locations == [
        StorageLocationRequest(workspace=workspace.resolve())
    ]


class _ExplodingApplication:
    def market_assets(self) -> dict[str, object]:
        raise RuntimeError("unexpected SECRET detail")

    def overview(self) -> dict[str, object]:
        raise RuntimeError("unexpected SECRET detail")

    def report(self, parameters: dict[str, tuple[str, ...]]) -> dict[str, object]:
        del parameters
        raise RuntimeError("unexpected SECRET detail")

    def market_chart(self, parameters: dict[str, tuple[str, ...]]) -> dict[str, object]:
        del parameters
        raise RuntimeError("unexpected SECRET detail")

    def fundamental_trend(self, parameters: dict[str, tuple[str, ...]]) -> dict[str, object]:
        del parameters
        raise RuntimeError("unexpected SECRET detail")

    def fundamental_research(
        self,
        parameters: dict[str, tuple[str, ...]],
    ) -> dict[str, object]:
        del parameters
        raise RuntimeError("unexpected SECRET detail")

    def fundamental_research_history(
        self,
        parameters: dict[str, tuple[str, ...]],
    ) -> dict[str, object]:
        del parameters
        raise RuntimeError("unexpected SECRET detail")

    def fundamental_analysis(
        self,
        parameters: dict[str, tuple[str, ...]],
    ) -> dict[str, object]:
        del parameters
        raise RuntimeError("unexpected SECRET detail")

    def run(self, payload: dict[str, object]) -> dict[str, object]:
        del payload
        raise RuntimeError("unexpected SECRET detail")


@contextmanager
def _server(application: object) -> Iterator[tuple[AaplLocalHttpServer, str]]:
    server = AaplLocalHttpServer(("127.0.0.1", 0), cast(AaplLocalWebApplication, application))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield server, f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _json_request(request: Request) -> tuple[int, dict[str, object], dict[str, str]]:
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        return error.code, json.loads(error.read()), dict(error.headers.items())
    with response:
        return response.status, json.loads(response.read()), dict(response.headers.items())


def test_local_server_serves_packaged_assets_with_security_headers() -> None:
    with _server(_ExplodingApplication()) as (_, root):
        with urlopen(f"{root}/", timeout=5) as response:
            body = response.read().decode("utf-8")
            headers = dict(response.headers.items())
        head = Request(f"{root}/", method="HEAD")
        with urlopen(head, timeout=5) as head_response:
            head_body = head_response.read()

        assert response.status == 200
        assert "Investment Analyst" in body
        assert "default-src 'self'" in headers["Content-Security-Policy"]
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["Cache-Control"] == "public, max-age=0, must-revalidate"
        assert head_response.status == 200
        assert head_body == b""

        compressed = Request(f"{root}/assets/app-core.js", headers={"Accept-Encoding": "gzip"})
        with urlopen(compressed, timeout=5) as compressed_response:
            compressed_body = compressed_response.read()
            compressed_headers = dict(compressed_response.headers.items())

        assert compressed_headers["Content-Encoding"] == "gzip"
        assert compressed_headers["Vary"] == "Accept-Encoding"
        assert b'const LOCALE = "es-PE"' in gzip.decompress(compressed_body)


def test_fixed_asset_registry_serves_every_component_with_correct_mime_get_head_gzip_security_and_no_store() -> (  # noqa: E501
    None
):
    assert tuple(route for route in _ASSETS if route != "/") == _CANONICAL_STATIC_ASSETS
    with _server(_ExplodingApplication()) as (_, root):
        for route in _CANONICAL_STATIC_ASSETS:
            with urlopen(
                Request(f"{root}{route}", headers={"Accept-Encoding": "identity"}),
                timeout=5,
            ) as response:
                body = response.read()
                headers = dict(response.headers.items())
            assert response.status == 200
            assert headers["Content-Type"] == _ASSETS[route][1]
            assert headers["Cache-Control"] == "public, max-age=0, must-revalidate"
            assert headers["X-Content-Type-Options"] == "nosniff"
            assert headers["X-Frame-Options"] == "DENY"
            assert "default-src 'self'" in headers["Content-Security-Policy"]

            with urlopen(Request(f"{root}{route}", method="HEAD"), timeout=5) as head_response:
                assert head_response.status == 200
                assert head_response.read() == b""
                assert head_response.headers["Content-Type"] == _ASSETS[route][1]
                assert head_response.headers["Cache-Control"] == (
                    "public, max-age=0, must-revalidate"
                )

            with urlopen(
                Request(f"{root}{route}", headers={"Accept-Encoding": "gzip"}),
                timeout=5,
            ) as compressed_response:
                compressed_body = compressed_response.read()
                compressed_headers = dict(compressed_response.headers.items())
            if len(body) >= _MIN_GZIP_BYTES:
                assert compressed_headers["Content-Encoding"] == "gzip"
                assert compressed_headers["Vary"] == "Accept-Encoding"
                assert gzip.decompress(compressed_body) == body
            else:
                assert "Content-Encoding" not in compressed_headers


def test_unknown_asset_remains_404_and_no_dynamic_path_resolution_exists() -> None:
    with _server(_ExplodingApplication()) as (_, root), pytest.raises(HTTPError) as error:
        urlopen(f"{root}/assets/not-listed-by-the-fixed-registry.js", timeout=5)
    assert error.value.code == 404


def test_no_generic_static_serving_wildcard_dynamic_path_cdn_module_import_map_or_lazy_loading() -> (  # noqa: E501
    None
):
    dispatch_source = inspect.getsource(AaplLocalRequestHandler._dispatch)
    assert "if parsed.path in server.assets:" in dispatch_source
    for forbidden in (
        "glob(",
        "rglob(",
        "Path(parsed.path",
        "joinpath(parsed.path",
        "resolve(parsed.path",
    ):
        assert forbidden not in dispatch_source

    with _server(_ExplodingApplication()) as (_, root):
        with urlopen(f"{root}/", timeout=5) as response:
            html = response.read().decode("utf-8")
        with urlopen(f"{root}/assets/styles.css", timeout=5) as response:
            styles_manifest = response.read().decode("utf-8")
        javascript = _read_composed_javascript(root)

    assert '<script type="module"' not in html
    assert '<script type="importmap"' not in html
    assert '<script src="http' not in html
    assert '<link rel="stylesheet" href="http' not in html
    assert 'loading="lazy"' not in html
    assert "import(" not in javascript
    assert all(f'src="{route}"' in html for route in _COMPOSED_JS_ASSETS)
    assert all(f'@import url("{route}");' in styles_manifest for route in _COMPOSED_CSS_ASSETS)


def test_market_chart_gzip_preserves_the_exact_canonical_json() -> None:
    class _LargeChartApplication(_ExplodingApplication):
        def market_chart(self, parameters: dict[str, tuple[str, ...]]) -> dict[str, object]:
            del parameters
            return {
                "schema_version": "test-market-chart-v1",
                "evidence": "0123456789abcdef" * 256,
            }

    with _server(_LargeChartApplication()) as (_, root):
        request = (
            f"{root}/api/market-chart?asset_id=equity%3Aus%3Aaapl&known_at=2026-07-16T15%3A46%3A09Z"
        )
        with urlopen(request, timeout=5) as response:
            canonical_body = response.read()
            canonical_headers = dict(response.headers.items())
        compressed = Request(request, headers={"Accept-Encoding": "gzip"})
        with urlopen(compressed, timeout=5) as response:
            compressed_body = response.read()
            compressed_headers = dict(response.headers.items())

    assert "Content-Encoding" not in canonical_headers
    assert compressed_headers["Content-Encoding"] == "gzip"
    assert compressed_headers["Vary"] == "Accept-Encoding"
    assert gzip.decompress(compressed_body) == canonical_body
    assert json.loads(canonical_body) == json.loads(gzip.decompress(compressed_body))


def test_local_assets_use_spanish_accessible_contextual_presentation() -> None:
    with _server(_ExplodingApplication()) as (_, root):
        with urlopen(f"{root}/", timeout=5) as response:
            html = response.read().decode("utf-8")
        with urlopen(f"{root}/assets/app.js", timeout=5) as response:
            javascript_content_type = response.headers["Content-Type"]
        javascript = _read_composed_javascript(root)
        with urlopen(f"{root}/assets/styles.css", timeout=5) as response:
            stylesheet_content_type = response.headers["Content-Type"]
        stylesheet = _read_composed_stylesheet(root)
        with urlopen(f"{root}/assets/tokens.css", timeout=5) as response:
            tokens_stylesheet = response.read().decode("utf-8")

    assert '<html lang="es" data-theme="dark">' in html
    assert "Saltar al contenido principal" in html
    assert "Análisis descriptivo." not in html
    assert "Precio, riesgo, actividad y tendencia" not in html
    assert "Ver contrato técnico JSON sin redondear" in html
    assert "Histórico de precio y volumen" in html
    assert "SMA 5" in html and "SMA 20" in html and "SMA 50" in html
    assert 'id="chart-settings"' in html
    assert 'id="sma-short-window"' in html
    assert 'id="sma-long-window"' in html
    assert 'id="sma-third-window"' in html
    assert 'id="sma-short-color"' in html
    assert 'id="sma-long-color"' in html
    assert "grid-template-columns: minmax(0, 1fr) auto" in stylesheet
    assert "transform: rotate(180deg)" in stylesheet
    assert ".sidebar.collapsed .primary-nav" in stylesheet
    assert 'id="sma-third-color"' in html
    assert 'id="chart-price-scale"' in html
    assert '<option value="logarithmic">Logarítmica</option>' in html
    assert 'data-chart-type="line"' in html
    assert 'data-chart-type="candlestick"' in html
    assert 'class="chart-type-button active" type="button" data-chart-type="candlestick"' in html
    assert 'id="chart-interval"' in html
    assert 'id="chart-zoom-reset"' not in html
    assert "Rueda: zoom · Arrastrar: desplazar · ← → recorrer" not in html
    assert 'id="snapshot-range-title"' in html
    assert "Último año" in html
    assert 'rel="icon"' in html
    assert '<option value="1w">1 semana · últimos 5 años</option>' in html
    assert '<option value="1mo">1 mes · historial completo</option>' in html
    assert "Consultar los datos visibles en una tabla" in html
    assert "Estadísticas técnicas" in html
    assert "Volatilidad 20" in html
    assert "Vol. relativo 20" in html
    assert "Evolución financiera" in html
    assert 'id="fundamental-chart-symbol">AAPL</span>' in html
    assert "Ingresos y resultado neto" in html
    assert "Ficha fundamental" in html
    assert "Métricas por área" in html
    assert 'id="candidate-inbox-panel"' in html
    assert 'id="candidate-status"' in html
    assert 'id="asset-preferences-panel"' in html
    assert 'id="asset-preferences-form"' in html
    assert 'role="group" aria-label="Preferencias por activo"' in html
    assert 'id="asset-preferences-status" role="status" aria-live="polite"' in html
    assert "Programado" not in html
    assert "<span>Automático</span>" in html
    assert 'data-preference-kind="scheduled_refresh"' not in javascript
    assert 'api("/api/v1/asset-preferences")' in javascript
    assert 'method: "PUT"' in javascript
    assert "en automático" in javascript
    assert "trabajos activos" in javascript
    assert "watchlist y favoritos no alteran la cola" in javascript
    assert "Scheduler desactivado; 0 trabajos efectivos." in javascript
    assert "scheduler desactivado; 0 trabajos efectivos" in javascript
    assert "localStorage.setItem" in javascript
    assert "asset-preferences" not in "".join(
        line for line in javascript.splitlines() if "localStorage" in line
    )
    assert ".preferences-table" in stylesheet
    assert "overflow-x: auto" in stylesheet
    assert 'api("/api/candidates?limit=50")' in javascript
    assert 'api("/api/candidates/transition"' in javascript
    assert 'id="candidate-notification-panel"' in html
    assert 'api("/api/v1/candidate-notifications")' in javascript
    assert 'api("/api/v1/candidate-notifications/acknowledge"' in javascript
    assert 'id="screening-rules-panel"' in html
    assert 'api("/api/screening-rules")' in javascript
    assert 'api("/api/screening-rules/update"' in javascript
    assert "api(`/api/screening-backtest?" in javascript
    assert ".screening-backtest-grid" in stylesheet
    assert "Fórmulas y evidencia exacta" in html
    assert "Cambiar al tema claro" in html
    assert 'id="lima-clock"' in html
    assert 'id="new-york-clock"' in html
    assert 'id="nyse-session-status"' in html
    assert "09:30–16:00 ET" in html
    assert "no evalúa feriados ni cierres" in html
    assert 'class="market-clock-strip"' in html
    assert html.index('class="market-clock-strip"') < html.index('<main id="contenido"')
    assert "market-clock-panel" not in html
    assert 'id="export-market-csv"' in html
    assert 'id="export-fundamental-csv"' in html
    assert 'id="export-fundamental-research-csv"' in html
    assert 'id="export-report-json"' in html
    assert 'id="valuation-nav-link"' in html
    assert 'id="valuation-card"' in html
    assert 'class="valuation-card" aria-busy="false"' in html
    assert 'id="valuation-evidence" tabindex="0"' in html
    assert 'id="valuation-history-metric"' in html
    assert 'id="export-valuation-history-json"' in html
    assert 'id="valuation-filing-picker"' in html
    assert 'id="valuation-filing-option"' in html
    assert 'id="query-valuation-filing"' in html
    assert 'id="valuation-filing-reset"' in html
    assert 'id="valuation-basis-title"' in html
    assert 'id="valuation-mode-note"' in html
    assert "data-valuation-only" in html
    assert 'id="crypto-derivatives-panel"' in html
    assert "data-crypto-derivatives-only" in html
    assert "Financiación acumulada 168 h" in html
    assert "Cambio DVOL 7 d" in html
    assert "Ausencias, limitaciones e identidades de evidencia" in html
    assert "api(`/api/v1/crypto-derivatives?${parameters.toString()}`)" in javascript
    assert "supportsCryptoDerivatives" in javascript
    assert "cryptoDerivativesRequest" in javascript
    assert ".crypto-derivatives-card" in stylesheet
    assert 'byId("fundamental-chart-symbol").textContent = presentation.symbol;' in javascript
    assert "Evolución fundamental de ${marketAssetPresentation().name}" in javascript
    assert 'byId("market-chart").setAttribute(' in javascript
    assert javascript_content_type == "text/javascript; charset=utf-8"
    assert stylesheet_content_type == "text/css; charset=utf-8"
    assert '"market.history.relative_volume"' in javascript
    assert 'kind: "multiple"' in javascript
    assert 'kind: "percentage"' in javascript
    assert "formatDecimalPrice(value, currency)" in javascript
    assert "formatScore(diagnostic.final_score)" in javascript
    assert "formatConfidence(diagnostic.confidence)" in javascript
    assert "JSON.stringify(report, null, 2)" in javascript
    assert "await queryReport();" in javascript
    assert 'intraday ? "/api/market-intraday" : "/api/market-chart"' in javascript
    assert "normalizeBtcIntradayChart(payload)" in javascript
    assert "market-intraday-refresh" in javascript
    assert "fundamental-refresh" in javascript
    assert "data-complete-analysis-only" in html
    assert '"5m", label: "5 min · últimas 24 h"' in javascript
    assert 'class="period-selector"' not in html
    assert 'class="period-button' not in html
    assert "data-period=" not in html
    assert 'auto: "1y"' in javascript
    assert '"1d": "1y"' in javascript
    assert '"1w": "5y"' in javascript
    assert '"1mo": "max"' in javascript
    assert 'parameters.set("period", requestedPeriod)' in javascript
    assert "chart.period !== requestedPeriod" in javascript
    assert "chart.coverage.earliest_selected_timestamp" in javascript
    assert "chart.coverage.latest_selected_timestamp" in javascript
    assert 'id="snapshot-range-cagr"' in html
    assert 'id="snapshot-range-drawdown"' in html
    assert 'id="chart-data-disclosure"' in html
    assert 'byId("chart-data-disclosure").addEventListener("toggle"' in javascript
    assert 'event.key === "ArrowLeft"' in javascript
    assert "function zoomMarketChart" in javascript
    assert "function visibleMarketChartPoints" in javascript
    assert 'addEventListener("wheel", handleMarketChartWheel, { passive: false })' in javascript
    assert "function panMarketChart" in javascript
    assert "host.onpointerdown" in javascript
    assert "host.setPointerCapture" in javascript
    assert "event.preventDefault()" in javascript
    assert "MINIMUM_CHART_VIEW_POINTS" in javascript
    assert 'const DEFAULT_TIME_ZONE = "America/Lima"' in javascript
    assert 'const NEW_YORK_TIME_ZONE = "America/New_York"' in javascript
    assert "function newYorkRegularSessionState" in javascript
    assert "const OVERVIEW_REFRESH_MS = 30_000" in javascript
    assert "const OVERVIEW_MAX_BACKOFF_MS = 5 * 60_000" in javascript
    assert "if (overviewRequestActive && overviewInFlightPromise)" in javascript
    assert "if (document.hidden) return" in javascript
    assert "() => refreshOverview({ manual: false })" in javascript
    assert 'document.addEventListener("visibilitychange", () => {' in javascript
    assert "refreshOverview({ manual: false })" in javascript
    assert "window.setTimeout(startMarketClocks, delay)" in javascript
    assert ".market-clock-strip" in stylesheet
    assert "window.requestAnimationFrame" in javascript
    assert 'event.key === "0"' in javascript
    assert "marketCsvRows(marketChartPayload, points)" in javascript
    assert 'document.querySelectorAll(".series-toggle")' in javascript
    assert '"market.history.rolling_daily_volatility"' in javascript
    assert "renderMarketSnapshot(chart, latest, latestPoint)" in javascript
    assert "chart.coverage.selected_sessions" in javascript
    assert "chart.coverage.displayed_points" in javascript
    assert '"aggregation_algorithm_version"' in javascript
    assert 'id="chart-point-period-label"' in html
    assert "renderFundamentalTrend" in javascript
    assert "api(`/api/fundamental-trend?${parameters.toString()}`" in javascript
    assert "api(`/api/fundamental-analysis?${parameters.toString()}`" in javascript
    assert "asset_id: selectedMarketAsset" in javascript
    assert "data-fundamental-only" in html
    assert "data-apple-only" not in html
    assert '"fundamental.research.free_cash_flow_margin"' in javascript
    assert '"fundamental.research.operating_cash_flow_to_net_income"' in javascript
    assert "function renderFundamentalResearch(payload)" in javascript
    assert "function renderCompanyProfile(classification)" in javascript
    assert "for (const section of payload.sections || [])" in javascript
    assert "classification.categories || []" in javascript
    assert "fundamental-lens" not in javascript
    assert ".fundamental-research-metric-change.increase" in stylesheet
    assert ".fundamental-research-metric-change.decrease" in stylesheet
    assert 'id="company-profile-title"' in html
    assert "Clasificación no determinada" in html
    assert "Métricas por área" in html
    assert "Último cierre" in html
    assert "Última sesión" not in html
    assert "Graham" not in html
    assert "Buffett" not in html
    assert "Lynch" not in html
    assert "compound_annual_growth_rate" in javascript
    assert "latest_change_from_previous_available" in javascript
    assert "window.localStorage.setItem(THEME_STORAGE_KEY, theme)" in javascript
    assert "window.localStorage.setItem(CHART_SETTINGS_STORAGE_KEY" in javascript
    assert 'id="market-asset-search"' in html
    assert 'id="market-asset-listbox"' in html
    assert 'api("/api/market-assets")' in javascript
    assert "marketAssetFromDescriptor(descriptor)" in javascript
    assert "descriptor.analysis.market_mode" in javascript
    assert "function isIntradayInterval" in javascript
    assert "const presentation = marketAssets[selectedMarketAsset];" in javascript
    assert 'selectedMarketAsset === "crypto:btc-usd"' not in javascript
    assert "MARKET_ASSETS" not in javascript
    assert "market-asset-select" not in html
    assert "market-asset-select" not in javascript
    assert 'byId("sidebar-toggle").addEventListener("click"' in javascript
    assert "chart.sma_windows[0] !== chartSettings.shortWindow" in javascript
    assert 'parameters.set("short_sma_window", String(chartSettings.shortWindow))' in javascript
    assert 'parameters.set("long_sma_window", String(chartSettings.longWindow))' in javascript
    assert 'parameters.set("third_sma_window", String(chartSettings.thirdWindow))' in javascript
    assert 'priceScale: "linear"' in javascript
    assert 'chartType: "candlestick"' in javascript
    assert 'chartSettings.priceScale === "logarithmic" ? Math.log' in javascript
    assert "for (const price of prices)" in javascript
    assert "Number.POSITIVE_INFINITY" in javascript
    assert "renderMarketChart(marketChartPayload, { preserveViewport: true })" in javascript
    assert "function appendCandlesticks" in javascript
    assert 'chartSettings.chartType === "candlestick"' in javascript
    assert "interval: chartSettings.interval" in javascript
    assert "function exportMarketCsv()" in javascript
    assert "function exportFundamentalCsv()" in javascript
    assert "function exportFundamentalResearchCsv()" in javascript
    assert "function exportReportJson()" in javascript
    assert "function renderValuation(payload)" in javascript
    assert "function exportValuationJson()" in javascript
    assert "function renderValuationHistory(payload" in javascript
    assert "function exportValuationHistoryJson()" in javascript
    assert "api(`/api/v1/valuation-history?${parameters.toString()}`)" in javascript
    assert "descriptor.has_corporate_valuation" in javascript
    assert "api(`/api/v1/valuation?${parameters.toString()}`)" in javascript
    assert "api(`/api/v1/valuation/filings?${parameters.toString()}`)" in javascript
    assert 'basis: "selected_annual_filing"' in javascript
    assert "function loadValuationFilingOptions" in javascript
    assert "function queryValuationFiling" in javascript
    assert "function resetValuationToLatest" in javascript
    assert "function invalidateValuationFilingSelection" in javascript
    assert "Ejercicio seleccionado" in javascript
    assert "último anual ni TTM" in javascript
    assert "sin ranking por cobertura" in javascript
    assert 'byId("valuation-filing-picker").addEventListener("toggle"' in javascript
    assert 'byId("valuation-filing-option").addEventListener("change"' in javascript
    assert 'byId("query-valuation-filing").addEventListener("click"' in javascript
    assert 'select.value = "";' in javascript
    assert '"long_sma_input_observation_ids"' in javascript
    assert '"third_sma_input_observation_ids"' in javascript
    assert '"observation_id"' in javascript
    assert "new Blob([content]" in javascript
    assert "URL.revokeObjectURL(url)" in javascript
    assert "document.createElementNS(SVG_NAMESPACE, tag)" in javascript
    assert "maximumFractionDigits: 2" in javascript
    assert ".market-chart-card" in stylesheet
    assert ".chart-settings" in stylesheet
    assert "width: 184px;" in stylesheet
    assert ".chart-settings-panel select" in stylesheet
    assert ".candlestick-bodies.positive" in stylesheet
    assert ".candlestick-bodies.negative" in stylesheet
    assert ".candlestick-current-bodies" in stylesheet
    assert ".volume-bars path" in stylesheet
    assert ".sma-fifty-line" in stylesheet
    assert ".chart-host.is-panning" in stylesheet
    assert "· En curso" in javascript
    assert ".chart-inspector" in stylesheet
    assert ".market-workbench" in stylesheet
    assert ".market-snapshot" in stylesheet
    # Color, ink-ramp and semantic-state tokens now live in tokens.css
    # (local-interface-design-system-v1); styles.css only consumes them.
    assert ':root[data-theme="dark"]' in tokens_stylesheet
    assert ".fundamental-workbench" in stylesheet
    assert ".fundamental-chart-svg" in stylesheet
    assert ".fundamental-research-grid" in stylesheet
    assert ".fundamental-research-audit" in stylesheet
    assert ".fundamental-research-metric-change" in stylesheet
    assert ".data-export-button" in stylesheet
    assert ".valuation-metrics" in stylesheet
    assert ".valuation-history-statistics" in stylesheet
    assert ".valuation-history-table" in stylesheet
    assert ".valuation-evidence-disclosure pre" in stylesheet
    assert ":focus-visible" in stylesheet
    assert "min-height: 44px" in stylesheet
    assert "prefers-reduced-motion" in stylesheet
    assert "forced-colors: active" in stylesheet
    startup = javascript[javascript.index("async function initialize()") :]
    assert startup.index("await loadMarketAssets();") < startup.index("initializeChartSettings();")
    assert "queryValuation()" not in startup


def test_asset_selection_invalidates_and_binds_listed_company_reports_by_asset() -> None:
    with _server(_ExplodingApplication()) as (_, root):
        javascript = _read_composed_javascript(root)

    selection = javascript[
        javascript.index("async function selectComboboxOption(assetId)") : javascript.index(
            'input.addEventListener("focus"',
            javascript.index("async function selectComboboxOption(assetId)"),
        )
    ]
    assert "clearActiveAssetContextSync(presentation);" in selection
    assert 'invalidateNavigationDependencies("asset_select", { assetId });' in selection
    assert "activateBoard(" in selection

    query = javascript[
        javascript.index("async function queryReport()") : javascript.index(
            'byId("report-form").addEventListener', javascript.index("async function queryReport()")
        )
    ]
    assert "if (!presentation?.hasFundamentals)" in query
    assert "const request = ++listedCompanyReportRequest;" in query
    assert "request !== listedCompanyReportRequest" in query
    assert "assetId !== selectedMarketAsset" in query
    assert "report?.asset?.asset_id !== assetId" in query


def test_icon_button_refresh_svg_is_preserved_on_busy_state() -> None:
    """Regression: setButtonBusy must not destroy the inner SVG of icon-only buttons.

    The refresh-overview button carries an inline SVG icon. Calling
    setButtonBusy with a text label must NOT replace its textContent when the
    button has the 'icon-button' CSS class. The busy state is instead signalled
    via aria-busy + disabled + a CSS spin animation on the SVG.
    """
    with _server(_ExplodingApplication()) as (_, root):
        javascript = _read_composed_javascript(root)
        stylesheet = _read_composed_stylesheet(root)
        with urlopen(f"{root}/", timeout=5) as response:
            html = response.read().decode("utf-8")

    # setButtonBusy must guard icon-button class: no textContent change for them.
    assert 'button.classList.contains("icon-button")' in javascript
    # The guard must appear inside setButtonBusy before the textContent write.
    busy_fn_start = javascript.index("function setButtonBusy(")
    busy_fn_body = javascript[busy_fn_start : busy_fn_start + 400]
    assert 'classList.contains("icon-button")' in busy_fn_body
    # textContent mutation must be conditional (inside an if block).
    assert "button.textContent" in busy_fn_body
    class_check_pos = busy_fn_body.index('classList.contains("icon-button")')
    text_pos = busy_fn_body.index("button.textContent")
    assert class_check_pos < text_pos, (
        "icon-button guard must appear before textContent mutation in setButtonBusy"
    )

    # CSS spin animation must be defined and applied to icon-button[aria-busy] svg.
    assert "@keyframes ia-spin" in stylesheet
    assert '.icon-button[aria-busy="true"] svg' in stylesheet
    assert "ia-spin" in stylesheet

    # The refresh-overview button must be an icon-button in the HTML
    # (so the guard actually protects it at runtime).
    assert 'id="refresh-overview"' in html
    assert 'class="icon-button"' in html
    refresh_btn_idx = html.index('id="refresh-overview"')
    icon_class_before = html.rfind('class="icon-button"', 0, refresh_btn_idx + 80)
    assert icon_class_before != -1, (
        "refresh-overview must carry the icon-button class so SVG is preserved"
    )

    # prefers-reduced-motion must suppress the animation.
    reduced_block_start = stylesheet.index("prefers-reduced-motion")
    reduced_block = stylesheet[reduced_block_start : reduced_block_start + 300]
    assert "animation-duration" in reduced_block

    # Desktop layout: main must not be capped at 1280px.
    assert "min(1280px" not in stylesheet, (
        "main/footer must not hard-cap at 1280px; desktop viewport should be better utilised"
    )
    assert "1800px" in stylesheet or "max-width: 100%" in stylesheet


def test_local_api_validates_and_delegates_run_report_and_overview(tmp_path: Path) -> None:
    runner = _FakeRunner()
    application = _FakeApplication()
    workspace = tmp_path / "workspace"
    controller = AaplLocalController(
        runner,
        application,
        workspace=workspace,
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        overview_status, overview, _ = _json_request(Request(f"{root}/api/overview"))
        assets_status, assets, _ = _json_request(Request(f"{root}/api/market-assets"))
        payload = json.dumps(
            {
                "asset_id": "equity:us:aapl",
                "market_start": "2025-01-01",
                "market_end": "2026-07-15",
                "fundamental_frequency": "quarterly",
                "refresh_mode": "auto",
                "requested_known_at": None,
                "require_complete": True,
            }
        ).encode("utf-8")
        run_status, run, _ = _json_request(
            Request(
                f"{root}/api/run",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        parameters = urlencode(
            {
                "known_at": "2026-07-16T15:46:09Z",
                "fundamental_frequency": "quarterly",
            }
        )
        report_status, report, _ = _json_request(Request(f"{root}/api/report?{parameters}"))
        chart_parameters = urlencode(
            {
                "asset_id": "equity:us:aapl",
                "known_at": "2026-07-16T15:46:09Z",
                "period": "1y",
                "interval": "1w",
                "short_sma_window": "10",
                "long_sma_window": "50",
                "third_sma_window": "100",
                "bollinger_window": "30",
                "bollinger_multiplier": "2.5",
            }
        )
        chart_status, chart, _ = _json_request(
            Request(f"{root}/api/market-chart?{chart_parameters}")
        )
        cached_chart_status, cached_chart, _ = _json_request(
            Request(f"{root}/api/market-chart?{chart_parameters}")
        )
        maximum_chart_parameters = urlencode(
            {
                "asset_id": "equity:us:aapl",
                "known_at": "2026-07-16T15:46:09Z",
                "period": "max",
            }
        )
        maximum_chart_status, maximum_chart, _ = _json_request(
            Request(f"{root}/api/market-chart?{maximum_chart_parameters}")
        )
        btc_chart_parameters = urlencode(
            {
                "asset_id": "crypto:btc-usd",
                "known_at": "2026-07-16T15:46:09Z",
                "period": "max",
                "interval": "1d",
            }
        )
        btc_chart_status, btc_chart, _ = _json_request(
            Request(f"{root}/api/market-chart?{btc_chart_parameters}")
        )
        cached_btc_chart_status, cached_btc_chart, _ = _json_request(
            Request(f"{root}/api/market-chart?{btc_chart_parameters}")
        )
        listed_chart_parameters = urlencode(
            {
                "asset_id": "equity:us:bvn",
                "known_at": "2026-07-16T15:46:09Z",
                "period": "1y",
                "interval": "1d",
            }
        )
        listed_chart_status, listed_chart, _ = _json_request(
            Request(f"{root}/api/market-chart?{listed_chart_parameters}")
        )
        btc_intraday_parameters = urlencode(
            {
                "asset_id": "crypto:btc-usd",
                "known_at": "2026-07-16T15:46:09Z",
                "interval": "5m",
            }
        )
        btc_intraday_status, btc_intraday, _ = _json_request(
            Request(f"{root}/api/market-intraday?{btc_intraday_parameters}")
        )
        cached_btc_intraday_status, cached_btc_intraday, _ = _json_request(
            Request(f"{root}/api/market-intraday?{btc_intraday_parameters}")
        )
        btc_refresh_payload = json.dumps(
            {
                "asset_id": "crypto:btc-usd",
                "market_start": "2015-07-20",
                "market_end": "2026-07-15",
                "refresh_mode": "auto",
                "requested_known_at": None,
            }
        ).encode("utf-8")
        btc_refresh_status, btc_refresh, _ = _json_request(
            Request(
                f"{root}/api/market-refresh",
                data=btc_refresh_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        listed_refresh_payload = json.dumps(
            {
                "asset_id": "equity:us:bvn",
                "market_start": "2016-01-01",
                "market_end": "2026-07-15",
                "refresh_mode": "auto",
                "requested_known_at": None,
            }
        ).encode("utf-8")
        listed_refresh_status, listed_refresh, _ = _json_request(
            Request(
                f"{root}/api/market-refresh",
                data=listed_refresh_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        btc_intraday_refresh_payload = json.dumps(
            {
                "asset_id": "crypto:btc-usd",
                "hours": 24,
                "requested_end": "2026-07-16T15:46:00Z",
            }
        ).encode("utf-8")
        btc_intraday_refresh_status, btc_intraday_refresh, _ = _json_request(
            Request(
                f"{root}/api/market-intraday-refresh",
                data=btc_intraday_refresh_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        fundamental_refresh_payload = json.dumps(
            {
                "asset_id": "equity:us:aapl",
                "frequency": "quarterly",
                "requested_known_at": "2026-07-16T15:46:09Z",
            }
        ).encode("utf-8")
        fundamental_refresh_status, fundamental_refresh, _ = _json_request(
            Request(
                f"{root}/api/fundamental-refresh",
                data=fundamental_refresh_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        quarterly_query = urlencode(
            {
                "asset_id": "equity:us:aapl",
                "known_at": "2026-07-16T15:46:09Z",
                "frequency": "quarterly",
            }
        )
        annual_query = urlencode(
            {
                "asset_id": "equity:us:aapl",
                "known_at": "2026-07-16T15:46:09Z",
                "frequency": "annual",
            }
        )
        trend_status, trend, _ = _json_request(
            Request(f"{root}/api/fundamental-trend?{quarterly_query}")
        )
        research_status, research, _ = _json_request(
            Request(f"{root}/api/fundamental-research?{quarterly_query}")
        )
        cached_research_status, cached_research, _ = _json_request(
            Request(f"{root}/api/fundamental-research?{quarterly_query}")
        )
        history_status, history, _ = _json_request(
            Request(f"{root}/api/fundamental-research-history?{annual_query}")
        )
        cached_history_status, cached_history, _ = _json_request(
            Request(f"{root}/api/fundamental-research-history?{annual_query}")
        )
        analysis_status, analysis, _ = _json_request(
            Request(f"{root}/api/fundamental-analysis?{quarterly_query}")
        )
        cached_analysis_status, cached_analysis, _ = _json_request(
            Request(f"{root}/api/fundamental-analysis?{quarterly_query}")
        )

    assert overview_status == 200
    assert overview["operational"]["status"] == "ready"
    assert overview["scheduler"] == {"enabled": False}
    assert assets_status == 200
    assert assets["schema_version"] == "market-asset-universe-v5"
    assert assets["catalog_version"] == 1
    assert len(assets["assets"]) == 34
    assets_by_id = {item["asset_id"]: item for item in assets["assets"]}
    assert assets_by_id["equity:us:aapl"]["analysis"]["fundamental_mode"] == "corporate"
    assert assets_by_id["equity:us:amd"]["has_fundamentals"] is True
    assert assets_by_id["equity:us:intc"]["has_fundamentals"] is True
    for asset_id in ("equity:us:mstr", "equity:us:mu", "equity:us:pltr"):
        assert assets_by_id[asset_id]["has_fundamentals"] is True
    for asset_id in (
        "equity:us:cde",
        "equity:us:hymc",
        "equity:us:mux",
        "equity:us:nem",
        "equity:us:scco",
    ):
        assert assets_by_id[asset_id]["has_fundamentals"] is True
    for asset_id in ("equity:us:b", "equity:us:bvn", "equity:us:tsm"):
        assert assets_by_id[asset_id]["has_fundamentals"] is True
        assert assets_by_id[asset_id]["fundamental_frequencies"] == ["annual"]
    assert assets_by_id["etf:us:ibit"]["analysis"]["fundamental_mode"] == "investment_fund"
    assert assets_by_id["crypto:btc-usd"]["analysis"]["market_mode"] == "crypto_spot"
    assert assets_by_id["crypto:btc-usd"]["supports_crypto_derivatives"] is True
    assert assets_by_id["crypto:eth-usd"]["source_id"] == "coinbase-exchange:eth-usd:daily-candles"
    assert assets_by_id["crypto:eth-usd"]["supports_crypto_derivatives"] is True
    assert assets_by_id["equity:us:aapl"]["supports_crypto_derivatives"] is False
    assert run_status == 200 and run["status"] == "succeeded"
    assert runner.requests[0].market_start == date(2025, 1, 1)
    assert runner.requests[0].market_end == date(2026, 7, 15)
    assert report_status == 200
    assert report["schema_version"] == "aapl-daily-diagnostic-report-v1"
    assert application.requests[0].known_at.isoformat() == "2026-07-16T15:46:09+00:00"
    assert application.locations[0].workspace == workspace.resolve()
    assert chart_status == 200
    assert chart["schema_version"] == "listed-market-chart-v1"
    assert chart["asset_id"] == "equity:us:aapl"
    assert chart["period"] == "1y"
    assert application.listed_chart_requests[0][0] == "equity:us:aapl"
    assert application.listed_chart_requests[0][1].known_at.isoformat() == (
        "2026-07-16T15:46:09+00:00"
    )
    assert application.listed_chart_requests[0][1].session_limit == 260
    assert application.listed_chart_requests[0][1].interval.value == "1w"
    assert application.listed_chart_requests[0][1].resolution.value == "weekly"
    assert application.listed_chart_requests[0][1].short_sma_window == 10
    assert application.listed_chart_requests[0][1].long_sma_window == 50
    assert application.listed_chart_requests[0][1].third_sma_window == 100
    assert application.listed_chart_requests[0][1].bollinger_window == 30
    assert application.listed_chart_requests[0][1].bollinger_multiplier == Decimal("2.5")
    assert application.listed_chart_locations[0].workspace == workspace.resolve()
    assert cached_chart_status == 200
    assert cached_chart == chart
    assert maximum_chart_status == 200
    assert maximum_chart["period"] == "max"
    assert application.listed_chart_requests[1][1].interval.value == "auto"
    assert application.listed_chart_requests[1][1].session_limit == 20_000
    assert len(application.listed_chart_requests) == 3
    assert btc_chart_status == 200
    assert btc_chart["schema_version"] == "crypto-spot-daily-market-chart-v1"
    assert btc_chart["asset_id"] == "crypto:btc-usd"
    assert cached_btc_chart_status == 200
    assert cached_btc_chart == btc_chart
    assert len(application.crypto_chart_requests) == 1
    assert application.crypto_chart_requests[0].asset_id == "crypto:btc-usd"
    assert application.crypto_chart_requests[0].interval.value == "1d"
    assert application.crypto_chart_requests[0].session_limit == 20_000
    assert application.crypto_chart_locations[0].workspace == workspace.resolve()
    assert listed_chart_status == 200
    assert listed_chart["schema_version"] == "listed-market-chart-v1"
    assert listed_chart["asset_id"] == "equity:us:bvn"
    assert application.listed_chart_requests[2][0] == "equity:us:bvn"
    assert application.listed_chart_locations[2].workspace == workspace.resolve()
    assert btc_intraday_status == 200
    assert btc_intraday["schema_version"] == "crypto-spot-intraday-chart-v1"
    assert btc_intraday["asset_id"] == "crypto:btc-usd"
    assert btc_intraday["interval"] == "5m"
    assert cached_btc_intraday_status == 200
    assert cached_btc_intraday == btc_intraday
    assert len(application.btc_intraday_chart_requests) == 1
    assert application.btc_intraday_chart_requests[0].interval is IntradayInterval.MINUTE_5
    assert application.btc_intraday_chart_requests[0].query_start.isoformat() == (
        "2026-07-15T15:46:00+00:00"
    )
    assert application.btc_intraday_chart_locations[0].workspace == workspace.resolve()
    assert btc_refresh_status == 200
    assert btc_refresh["schema_version"] == "crypto-spot-daily-market-refresh-v1"
    assert btc_refresh["asset_id"] == "crypto:btc-usd"
    assert btc_refresh["traceability_verified"] is True
    assert application.crypto_refresh_requests == [
        CryptoSpotDailyRefreshRequest(
            asset_id="crypto:btc-usd",
            market_start=date(2015, 7, 20),
            market_end=date(2026, 7, 15),
        )
    ]
    assert application.crypto_refresh_locations[0].workspace == workspace.resolve()
    assert listed_refresh_status == 200
    assert listed_refresh["schema_version"] == "listed-market-refresh-v1"
    assert application.listed_refresh_requests[0].asset_id == "equity:us:bvn"
    assert application.listed_refresh_locations[0].workspace == workspace.resolve()
    assert btc_intraday_refresh_status == 200
    assert btc_intraday_refresh["schema_version"] == "crypto-spot-intraday-refresh-v1"
    assert btc_intraday_refresh["asset_id"] == "crypto:btc-usd"
    assert btc_intraday_refresh["traceability_verified"] is True
    assert application.btc_intraday_refresh_requests == [
        CryptoSpotIntradayRefreshRequest(
            asset_id="crypto:btc-usd",
            requested_end=datetime(2026, 7, 16, 15, 46, tzinfo=UTC),
        )
    ]
    assert application.btc_intraday_refresh_locations[0].workspace == workspace.resolve()
    assert fundamental_refresh_status == 200
    assert fundamental_refresh["schema_version"] == "sec-issuer-fundamental-refresh-v1"
    assert fundamental_refresh["asset_id"] == "equity:us:aapl"
    assert application.fundamental_refresh_requests == [
        SecIssuerFundamentalRefreshRequest(
            asset_id="equity:us:aapl",
            frequency=DataFrequency.QUARTERLY,
            requested_known_at=datetime(2026, 7, 16, 15, 46, 9, tzinfo=UTC),
        )
    ]
    assert application.fundamental_refresh_locations[0].workspace == workspace.resolve()
    assert application.fundamental_refresh_identities == [
        SecEdgarIdentity("Investment Analyst tests@example.com")
    ]
    assert trend_status == 200
    assert trend["schema_version"] == "aapl-fundamental-trend-v1"
    assert trend["frequency"] == "quarterly"
    assert trend["period_limit"] == 8
    assert application.trend_asset_ids == ["equity:us:aapl"]
    assert application.trend_requests[0].known_at.isoformat() == "2026-07-16T15:46:09+00:00"
    assert application.trend_locations[0].workspace == workspace.resolve()
    assert research_status == 200
    assert research["schema_version"] == "aapl-fundamental-research-v2"
    assert research["frequency"] == "quarterly"
    assert research["period_limit"] == 8
    assert cached_research_status == 200
    assert cached_research == research
    assert len(application.research_requests) == 1
    assert application.research_asset_ids == ["equity:us:aapl"]
    assert application.research_requests[0].known_at.isoformat() == ("2026-07-16T15:46:09+00:00")
    assert application.research_locations[0].workspace == workspace.resolve()
    assert history_status == 200
    assert history["schema_version"] == "aapl-fundamental-research-history-v2"
    assert history["request"]["frequency"] == "annual"
    assert history["request"]["limit"] == 5
    assert cached_history_status == 200
    assert cached_history == history
    assert len(application.research_history_requests) == 1
    assert application.research_history_asset_ids == ["equity:us:aapl"]
    assert application.research_history_locations[0].workspace == workspace.resolve()
    assert analysis_status == 200
    assert analysis["schema_version"] == "aapl-fundamental-analysis-v1"
    assert analysis["request"]["frequency"] == "quarterly"
    assert analysis["request"]["limit"] == 8
    assert cached_analysis_status == 200
    assert cached_analysis == analysis
    assert len(application.analysis_requests) == 1
    assert application.analysis_asset_ids == ["equity:us:aapl"]
    assert application.analysis_locations[0].workspace == workspace.resolve()


def test_listed_company_report_requires_corporate_asset_before_reading_storage(
    tmp_path: Path,
) -> None:
    runner = _FakeRunner()
    application = _FakeApplication()
    controller = AaplLocalController(
        runner,
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    parameters = urlencode(
        {
            "asset_id": "equity:us:amd",
            "known_at": "2026-07-16T15:46:09Z",
            "fundamental_frequency": "quarterly",
        }
    )
    with _server(web) as (_, root):
        status, payload, _ = _json_request(
            Request(f"{root}/api/listed-company-report?{parameters}")
        )
        unsupported_parameters = urlencode(
            {
                "asset_id": "etf:us:gbtc",
                "known_at": "2026-07-16T15:46:09Z",
                "fundamental_frequency": "quarterly",
            }
        )
        unsupported_status, unsupported, _ = _json_request(
            Request(f"{root}/api/listed-company-report?{unsupported_parameters}")
        )

    assert status == 200
    assert payload["schema_version"] == "listed-company-diagnostic-report-v1"
    assert application.listed_company_report_requests[0].asset_id == "equity:us:amd"
    assert (
        application.listed_company_report_locations[0].workspace
        == (tmp_path / "workspace").resolve()
    )
    assert unsupported_status == 400
    assert unsupported["error"]["code"] == "invalid_request"
    assert len(application.listed_company_report_requests) == 1


def test_asset_preferences_get_put_conflict_and_invalid_payload_are_provider_free(
    tmp_path: Path,
) -> None:
    runner = _FakeRunner()
    application = _FakeApplication()
    controller = AaplLocalController(
        runner,
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    preference_path = tmp_path / "state/asset_preferences_state_v1.json"
    store = AssetPreferencesStore(
        preference_path,
        clock=lambda: datetime(2026, 8, 2, tzinfo=UTC),
        revision_id_factory=lambda: UUID("00000000-0000-4000-8000-000000000301"),
    )
    seed = cli_seed_asset_preferences(
        controller.market_assets(),
        ("equity:us:aapl",),
    )
    preferences = AssetPreferencesService(
        store,
        controller.market_assets(),
        seed,
        scheduler=None,
        job_factory=None,
    )
    web = AaplLocalWebApplication(controller, None, asset_preferences=preferences)

    with _server(web) as (_, root):
        initial_status, initial, _ = _json_request(Request(f"{root}/api/v1/asset-preferences"))
        assert not preference_path.exists()
        entries = (
            AssetPreferenceEntry(
                asset_id="crypto:btc-usd",
                watchlist=True,
                favorite=True,
                scheduled_refresh=True,
            ),
            AssetPreferenceEntry(
                asset_id="equity:us:aapl",
                watchlist=True,
                favorite=False,
                scheduled_refresh=False,
            ),
        )
        body = json.dumps(
            {
                "schema_version": "asset-preferences-update-v1",
                "expected_revision_id": initial["revision_id"],
                "expected_fingerprint": initial["fingerprint"],
                "entries": [item.model_dump(mode="json") for item in entries],
            }
        ).encode()
        updated_status, updated, _ = _json_request(
            Request(
                f"{root}/api/v1/asset-preferences",
                data=body,
                headers={"Content-Type": "application/json"},
                method="PUT",
            )
        )
        stale_status, stale, _ = _json_request(
            Request(
                f"{root}/api/v1/asset-preferences",
                data=body,
                headers={"Content-Type": "application/json"},
                method="PUT",
            )
        )
        invalid_document = json.loads(body)
        invalid_document["expected_revision_id"] = updated["revision_id"]
        invalid_document["expected_fingerprint"] = updated["fingerprint"]
        invalid_document["entries"][0]["favorite"] = 1
        invalid_status, invalid, _ = _json_request(
            Request(
                f"{root}/api/v1/asset-preferences",
                data=json.dumps(invalid_document).encode(),
                headers={"Content-Type": "application/json"},
                method="PUT",
            )
        )
        overview_status, overview, _ = _json_request(Request(f"{root}/api/overview"))
        compact_status, compact, _ = _json_request(Request(f"{root}/api/v1/overview"))

    assert initial_status == 200
    assert initial["schema_version"] == "asset-preferences-view-v1"
    assert initial["source"] == "cli_seed"
    initial_aapl = next(item for item in initial["assets"] if item["asset_id"] == "equity:us:aapl")
    assert initial_aapl["scheduled_refresh"] is True
    assert initial_aapl["effective_scheduled_refresh"] is False
    assert initial["scheduled_asset_count"] == 0
    assert initial["scheduled_job_count"] == 0
    assert updated_status == 200
    assert updated["source"] == "persisted"
    assert updated["revision_id"] == "00000000-0000-4000-8000-000000000301"
    assert updated["assets"][0]["schema_version"] == "asset-preference-projection-v1"
    assert updated["assets"][0]["asset_id"] == "crypto:btc-usd"
    assert updated["assets"][0]["scheduled_refresh"] is True
    assert updated["assets"][0]["effective_scheduled_refresh"] is False
    assert updated["scheduled_asset_count"] == 0
    assert updated["scheduled_job_count"] == 0
    assert stale_status == 409
    assert stale["error"]["code"] == "asset_preferences_conflict"
    assert invalid_status == 400
    assert invalid["error"]["code"] == "invalid_request"
    assert overview_status == 200
    assert overview["scheduler"] == {"enabled": False}
    assert overview["asset_preferences"]["scheduled_asset_count"] == 0
    assert overview["asset_preferences"]["scheduled_job_count"] == 0
    assert compact_status == 200
    assert compact["scheduler_enabled"] is False
    assert compact["scheduled_asset_count"] == 0
    assert compact["scheduled_job_count"] == 0
    state = store.load()
    assert state is not None
    assert len(state.revisions) == 1
    assert application.crypto_refresh_requests == []
    assert application.listed_refresh_requests == []
    assert application.fundamental_refresh_requests == []


def test_preference_update_and_overview_do_not_wait_for_active_provider(
    tmp_path: Path,
) -> None:
    runner = _FakeRunner()
    application = _FakeApplication()
    controller = AaplLocalController(
        runner,
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    provider_started = threading.Event()
    provider_release = threading.Event()
    provider_calls = 0

    def provider(invocation: ScheduledJobInvocation) -> ScheduledJobExecution:
        nonlocal provider_calls
        provider_calls += 1
        provider_started.set()
        assert provider_release.wait(timeout=5)
        return ScheduledJobExecution(
            job_id=invocation.definition.job_id,
            effective_known_at=invocation.started_at,
            evidence_changed=False,
            source_ids=("test-source",),
            created_count=0,
            reused_count=1,
        )

    def jobs(asset_ids: tuple[str, ...]) -> tuple[RegisteredScheduledJob, ...]:
        return tuple(
            RegisteredScheduledJob(
                ScheduledJobDefinition(
                    job_id=f"test:{asset_id}:market-daily",
                    asset_id=asset_id,
                    provider="test",
                    domain=ScheduledJobDomain.MARKET_DAILY,
                    data_frequency="day_1",
                ),
                provider,
            )
            for asset_id in asset_ids
        )

    scheduler = MultiAssetScheduler(
        jobs(("equity:us:aapl",)),
        MultiAssetScheduleStateStore(tmp_path / "state/schedule.json"),
        clock=lambda: datetime(2026, 8, 2, hour=12, minute=5, tzinfo=UTC),
    )
    seed = cli_seed_asset_preferences(
        controller.market_assets(),
        ("equity:us:aapl",),
    )
    preferences = AssetPreferencesService(
        AssetPreferencesStore(
            tmp_path / "state/preferences.json",
            clock=lambda: datetime(2026, 8, 2, hour=12, minute=6, tzinfo=UTC),
        ),
        controller.market_assets(),
        seed,
        scheduler=scheduler,
        job_factory=jobs,
    )
    web = AaplLocalWebApplication(controller, scheduler, asset_preferences=preferences)
    tick = threading.Thread(target=scheduler.tick)
    tick.start()
    assert provider_started.wait(timeout=5)
    entry = AssetPreferenceEntry(
        asset_id="crypto:btc-usd",
        watchlist=True,
        favorite=False,
        scheduled_refresh=True,
    )
    body = json.dumps(
        {
            "schema_version": "asset-preferences-update-v1",
            "expected_revision_id": None,
            "expected_fingerprint": seed.fingerprint,
            "entries": [entry.model_dump(mode="json")],
        }
    ).encode()

    try:
        with _server(web) as (_, root):
            started = time.perf_counter()
            update_status, updated, _ = _json_request(
                Request(
                    f"{root}/api/v1/asset-preferences",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="PUT",
                )
            )
            overview_status, overview, _ = _json_request(Request(f"{root}/api/overview"))
            elapsed = time.perf_counter() - started
            compact_started = time.perf_counter()
            compact_status, compact, _ = _json_request(Request(f"{root}/api/v1/overview"))
            compact_elapsed = time.perf_counter() - compact_started
    finally:
        provider_release.set()
        tick.join(timeout=5)

    assert update_status == 200
    assert updated["scheduled_job_count"] == 1
    assert updated["scheduled_asset_count"] == 1
    updated_by_id = {row["asset_id"]: row for row in updated["assets"]}
    assert updated_by_id["equity:us:aapl"]["effective_scheduled_refresh"] is True
    assert updated_by_id["crypto:btc-usd"]["watchlist"] is True
    assert updated_by_id["crypto:btc-usd"]["effective_scheduled_refresh"] is False
    assert overview_status == 200
    assert overview["scheduler"]["jobs"][0]["definition"]["asset_id"] == "equity:us:aapl"
    assert elapsed < 2.5
    assert compact_status == 200
    assert compact["schema_version"] == "operational-overview-snapshot-v1"
    assert compact["scheduled_job_count"] == 1
    assert compact["scheduled_asset_count"] == 1
    assert len(json.dumps(compact).encode()) < 20_000
    assert compact_elapsed < 0.1
    assert provider_calls == 1
    assert not tick.is_alive()


def test_full_catalog_preferences_v1_compatibility_empty_watchlist_and_no_scheduler(
    tmp_path: Path,
) -> None:
    runtime = ApplicationRuntime.create_default()
    real_application = InvestmentAnalystApplication(runtime)
    universe = real_application.list_market_assets()
    runner = _FakeRunner()
    application = _FakeApplication()
    controller = AaplLocalController(
        runner,
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    config = LocalWatchlistScheduleConfig(
        timezone="America/Lima",
        run_at=datetime(2026, 8, 2, 7, 0, tzinfo=UTC).time(),
        crypto_daily_run_at=datetime(2026, 8, 2, 6, 0, tzinfo=UTC).time(),
        market_start=date(2025, 1, 1),
        market_end_lag_days=1,
        fundamental_frequency=DataFrequency.QUARTERLY,
        selected_asset_ids=(),
        selection_is_explicit=False,
        include_intraday=True,
        include_smv_registry=True,
        include_macro=False,
        crypto_derivatives_asset_ids=real_application.list_crypto_derivatives_assets(),
        sec_cusip_asset_ids=real_application.list_sec_cusip_assets(),
    )
    jobs = build_local_watchlist_jobs(controller, universe, config)
    scheduler = MultiAssetScheduler(
        jobs,
        MultiAssetScheduleStateStore(tmp_path / "state/schedule.json"),
        clock=lambda: datetime(2026, 8, 2, hour=12, minute=5, tzinfo=UTC),
    )
    store = AssetPreferencesStore(
        tmp_path / "state/preferences.json",
        clock=lambda: datetime(2026, 8, 2, hour=12, minute=6, tzinfo=UTC),
    )
    seed = cli_seed_asset_preferences(universe, ("equity:us:aapl",))
    legacy_entries = (
        AssetPreferenceEntry(
            asset_id="crypto:btc-usd",
            watchlist=True,
            favorite=True,
            scheduled_refresh=True,
        ),
        AssetPreferenceEntry(
            asset_id="equity:us:aapl",
            watchlist=True,
            favorite=False,
            scheduled_refresh=True,
        ),
    )
    persisted, _ = store.apply(
        AssetPreferencesUpdate(
            expected_revision_id=None,
            expected_fingerprint=seed.fingerprint,
            entries=legacy_entries,
        ),
        seed,
    )
    preferences = AssetPreferencesService(
        store,
        universe,
        seed,
        scheduler=scheduler,
        job_factory=None,
    )
    initial_definitions = scheduler.registered_job_definitions()
    web = AaplLocalWebApplication(controller, scheduler, asset_preferences=preferences)

    with _server(web) as (_, root):
        get_status, view, _ = _json_request(Request(f"{root}/api/v1/asset-preferences"))
        assert get_status == 200
        assert view["scheduler_enabled"] is True
        assert view["watchlist_count"] == 2
        assert view["favorite_count"] == 1
        assert view["scheduled_asset_count"] == len(universe.assets) == 34
        assert view["scheduled_job_count"] == len(initial_definitions)
        assert all(
            row["effective_scheduled_refresh"] and len(row["job_ids"]) >= 1
            for row in view["assets"]
        )

        removed_watchlist_payload = json.dumps(
            {
                "schema_version": "asset-preferences-update-v1",
                "expected_revision_id": view["revision_id"],
                "expected_fingerprint": view["fingerprint"],
                "entries": [
                    {
                        "asset_id": "crypto:btc-usd",
                        "watchlist": True,
                        "favorite": True,
                        "scheduled_refresh": True,
                    },
                    {
                        "asset_id": "equity:us:aapl",
                        "watchlist": False,
                        "favorite": False,
                        "scheduled_refresh": False,
                    },
                ],
            }
        ).encode()
        put_status, after_remove, _ = _json_request(
            Request(
                f"{root}/api/v1/asset-preferences",
                data=removed_watchlist_payload,
                headers={"Content-Type": "application/json"},
                method="PUT",
            )
        )
        assert put_status == 200
        assert after_remove["watchlist_count"] == 1
        assert after_remove["scheduled_asset_count"] == 34
        assert after_remove["scheduled_job_count"] == len(initial_definitions)

        conflict_status, conflict_body, _ = _json_request(
            Request(
                f"{root}/api/v1/asset-preferences",
                data=removed_watchlist_payload,
                headers={"Content-Type": "application/json"},
                method="PUT",
            )
        )
        assert conflict_status == 409
        assert conflict_body["error"]["code"] == "asset_preferences_conflict"

        empty_payload = json.dumps(
            {
                "schema_version": "asset-preferences-update-v1",
                "expected_revision_id": after_remove["revision_id"],
                "expected_fingerprint": after_remove["fingerprint"],
                "entries": [],
            }
        ).encode()
        empty_status, after_empty, _ = _json_request(
            Request(
                f"{root}/api/v1/asset-preferences",
                data=empty_payload,
                headers={"Content-Type": "application/json"},
                method="PUT",
            )
        )
        assert empty_status == 200
        assert after_empty["watchlist_count"] == 0
        assert after_empty["scheduled_asset_count"] == 34
        assert after_empty["scheduled_job_count"] == len(initial_definitions)
        _, compact_ov, _ = _json_request(Request(f"{root}/api/v1/overview"))
        assert compact_ov["watchlist_asset_count"] == 0
        assert compact_ov["scheduled_asset_count"] == 34
        assert compact_ov["scheduled_job_count"] == len(initial_definitions)

    assert scheduler.registered_job_definitions() == initial_definitions
    assert len(store.load_history()) == 3
    assert persisted.revision_id == store.load_history()[0].revision_id

    disabled_preferences = AssetPreferencesService(
        store,
        universe,
        seed,
        scheduler=None,
        job_factory=None,
    )
    disabled_web = AaplLocalWebApplication(
        controller,
        None,
        asset_preferences=disabled_preferences,
    )
    with _server(disabled_web) as (_, root):
        _, disabled_view, _ = _json_request(Request(f"{root}/api/v1/asset-preferences"))
        _, disabled_compact, _ = _json_request(Request(f"{root}/api/v1/overview"))
    assert disabled_view["scheduler_enabled"] is False
    assert disabled_view["scheduled_asset_count"] == 0
    assert disabled_view["scheduled_job_count"] == 0
    assert all(
        not row["effective_scheduled_refresh"] and row["job_ids"] == []
        for row in disabled_view["assets"]
    )
    assert disabled_compact["scheduler_enabled"] is False
    assert disabled_compact["scheduled_asset_count"] == 0
    assert disabled_compact["scheduled_job_count"] == 0


def test_local_api_exposes_empty_persistent_alert_inbox(tmp_path: Path) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    alerts = OperationalAlertStateStore(tmp_path / "state" / "alerts.json")
    candidates = AnalyticalScreeningStateStore(tmp_path / "state" / "analytical.json")

    with _server(AaplLocalWebApplication(controller, None, alerts, candidates)) as (_, root):
        overview_status, overview, _ = _json_request(Request(f"{root}/api/overview"))
        inbox_status, inbox, _ = _json_request(Request(f"{root}/api/alerts?limit=10"))
        invalid_status, invalid, _ = _json_request(Request(f"{root}/api/alerts?limit=0"))
        candidate_status, candidate_inbox, _ = _json_request(
            Request(f"{root}/api/candidates?limit=10")
        )
        invalid_candidate_status, invalid_candidate, _ = _json_request(
            Request(f"{root}/api/candidates?unknown=true")
        )
        missing_candidate_status, missing_candidate, _ = _json_request(
            Request(
                f"{root}/api/candidates/transition",
                data=json.dumps(
                    {
                        "candidate_id": "00000000-0000-4000-8000-000000000001",
                        "status": "seen",
                    }
                ).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )

    assert overview_status == 200
    assert overview["alerts"]["enabled"] is True
    assert overview["alerts"]["silent_mode"] is True
    assert overview["candidates"]["enabled"] is True
    assert overview["candidates"]["silent_mode"] is True
    assert inbox_status == 200
    assert inbox["total"] == 0
    assert inbox["events"] == []
    assert invalid_status == 400
    assert invalid["error"]["code"] == "invalid_request"
    assert candidate_status == 200
    assert candidate_inbox["total"] == 0
    assert candidate_inbox["items"] == []
    assert invalid_candidate_status == 400
    assert invalid_candidate["error"]["code"] == "invalid_request"
    assert missing_candidate_status == 400
    assert missing_candidate["error"]["code"] == "invalid_request"


def test_local_api_lists_and_acknowledges_candidate_notifications(tmp_path: Path) -> None:
    controller = AaplLocalController(
        _FakeRunner(),
        _FakeApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    store = CandidateNotificationStore(tmp_path / "state" / "notifications.json")
    candidate_id = UUID("00000000-0000-4000-8000-000000000001")
    item = CandidateNotification(
        notification_id=notification_id(candidate_id),
        candidate_id=candidate_id,
        activation_result_id=UUID("00000000-0000-4000-8000-000000000002"),
        asset_id="crypto:btc-usd",
        rule_id="market.test",
        as_of=datetime(2026, 1, 1, tzinfo=UTC),
        created_at=datetime(2026, 1, 2, tzinfo=UTC),
        payload=CandidateNotificationPayload(
            rule_name_es="Regla de prueba",
            explanation_es="Evidencia compacta de prueba.",
            conditions=(
                {
                    "condition_id": "market.test",
                    "state": "met",
                    "metric_key": "market.test",
                    "unit": "ratio",
                    "explanation_es": "Condición satisfecha.",
                },
            ),
        ),
    )
    store.enqueue(item)

    with _server(AaplLocalWebApplication(controller, None, notification_store=store)) as (_, root):
        overview_status, overview, _ = _json_request(Request(f"{root}/api/overview"))
        listed_status, listed, _ = _json_request(Request(f"{root}/api/v1/candidate-notifications"))
        acknowledged_status, acknowledged, _ = _json_request(
            Request(
                f"{root}/api/v1/candidate-notifications/acknowledge",
                data=json.dumps({"notification_id": str(item.notification_id)}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        repeated_status, repeated, _ = _json_request(
            Request(
                f"{root}/api/v1/candidate-notifications/acknowledge",
                data=json.dumps({"notification_id": str(item.notification_id)}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        reloaded_status, reloaded, _ = _json_request(
            Request(f"{root}/api/v1/candidate-notifications")
        )
        invalid_status, invalid, _ = _json_request(
            Request(f"{root}/api/v1/candidate-notifications?limit=1")
        )
        unknown_status, unknown, _ = _json_request(
            Request(
                f"{root}/api/v1/candidate-notifications/acknowledge",
                data=json.dumps(
                    {"notification_id": "00000000-0000-4000-8000-000000000099"}
                ).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )

    assert overview_status == 200
    assert overview["notifications"] == {"enabled": True, "total": 1, "pending_count": 1}
    assert listed_status == 200
    assert listed["schema_version"] == "candidate-notification-inbox-v1"
    assert listed["pending_count"] == 1
    assert listed["items"] == [{"item": item.model_dump(mode="json"), "status": "pending"}]
    assert acknowledged_status == 200
    assert acknowledged["changed"] is True
    assert repeated_status == 200
    assert repeated["changed"] is False
    assert reloaded_status == 200
    assert reloaded["pending_count"] == 0
    assert reloaded["items"][0]["status"] == "acknowledged"
    assert invalid_status == 400
    assert invalid["error"]["code"] == "invalid_request"
    assert unknown_status == 400
    assert unknown["error"]["code"] == "invalid_request"


class _FakeDesktopNotifications:
    def __init__(self) -> None:
        self.configured: list[bool] = []
        self.tests = 0

    def _status(self, *, enabled: bool, offset: int = 0, limit: int = 50):
        return DesktopNotificationStatus(
            enabled=enabled,
            enabled_at=datetime(2026, 1, 1, tzinfo=UTC) if enabled else None,
            updated_at=datetime(2026, 1, 1, tzinfo=UTC),
            capability=DesktopNotificationCapability(
                available=True,
                checked_at=datetime(2026, 1, 1, tzinfo=UTC),
            ),
            last_test_at=None,
            last_test_accepted=None,
            last_test_reason=None,
            total=0,
            pending_count=0,
            attempting_count=0,
            accepted_count=0,
            retry_wait_count=0,
            unknown_count=0,
            cancelled_count=0,
            failed_count=0,
            state_bytes=0,
            budget_bytes=MAX_STATE_BYTES,
            retained_limit=MAX_RETAINED_DELIVERIES,
            budget_exceeded=False,
            next_attempt_at=None,
            offset=offset,
            limit=limit,
            returned=0,
            truncated=False,
            deliveries=(),
        )

    def status(self, *, offset: int = 0, limit: int = 50):
        return self._status(
            enabled=bool(self.configured and self.configured[-1]),
            offset=offset,
            limit=limit,
        )

    def configure(self, *, enabled: bool):
        self.configured.append(enabled)
        return self.status()

    def test(self):
        self.tests += 1
        return DesktopNotificationTestResponse(
            accepted=True,
            checked_at=datetime(2026, 1, 1, tzinfo=UTC),
            capability=DesktopNotificationCapability(
                available=True,
                checked_at=datetime(2026, 1, 1, tzinfo=UTC),
            ),
        )


class _FailingDesktopNotifications(_FakeDesktopNotifications):
    def configure(self, *, enabled: bool):
        raise DesktopNotificationChannelError(DesktopNotificationReason.REGISTRATION_FAILED)

    def test(self):
        raise DesktopNotificationRateLimitError("too soon")


def test_local_api_desktop_notifications_is_bounded_and_read_only(tmp_path: Path) -> None:
    controller = AaplLocalController(
        _FakeRunner(),
        _FakeApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    service = _FakeDesktopNotifications()
    with _server(AaplLocalWebApplication(controller, None, desktop_notifications=service)) as (
        _,
        root,
    ):
        status, payload, _ = _json_request(
            Request(f"{root}/api/v1/desktop-notifications?offset=0&limit=10")
        )
        invalid_limit, invalid_limit_payload, _ = _json_request(
            Request(f"{root}/api/v1/desktop-notifications?limit=101")
        )
        invalid_offset, _, _ = _json_request(
            Request(f"{root}/api/v1/desktop-notifications?offset=abc")
        )
        unknown_parameter, _, _ = _json_request(
            Request(f"{root}/api/v1/desktop-notifications?probe=true")
        )
        invalid_configure, _, _ = _json_request(
            Request(
                f"{root}/api/v1/desktop-notifications/configure",
                data=json.dumps({"enabled": "yes"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        configured_status, configured, _ = _json_request(
            Request(
                f"{root}/api/v1/desktop-notifications/configure",
                data=json.dumps({"enabled": True}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        invalid_test, _, _ = _json_request(
            Request(
                f"{root}/api/v1/desktop-notifications/test",
                data=json.dumps({"confirm": False}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        tested_status, tested, _ = _json_request(
            Request(
                f"{root}/api/v1/desktop-notifications/test",
                data=json.dumps({"confirm": True}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
    assert status == 200
    assert payload["schema_version"] == "desktop-notification-status-v1"
    assert payload["offset"] == 0
    assert payload["limit"] == 10
    assert payload["enabled"] is False
    assert invalid_limit == 400
    assert invalid_limit_payload["error"]["code"] == "invalid_request"
    assert invalid_offset == 400
    assert unknown_parameter == 400
    assert invalid_configure == 400
    assert configured_status == 200
    assert configured["enabled"] is True
    assert service.configured == [True]
    assert invalid_test == 400
    assert tested_status == 200
    assert tested["accepted"] is True
    assert service.tests == 1


def test_local_api_desktop_notifications_defaults_disabled_without_a_service(
    tmp_path: Path,
) -> None:
    controller = AaplLocalController(
        _FakeRunner(),
        _FakeApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    with _server(AaplLocalWebApplication(controller, None)) as (_, root):
        status, payload, _ = _json_request(Request(f"{root}/api/v1/desktop-notifications"))
    assert status == 200
    assert payload["enabled"] is False
    assert payload["total"] == 0
    assert payload["deliveries"] == []


def test_local_api_maps_desktop_channel_failures(tmp_path: Path) -> None:
    controller = AaplLocalController(
        _FakeRunner(),
        _FakeApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    service = _FailingDesktopNotifications()
    with _server(AaplLocalWebApplication(controller, None, desktop_notifications=service)) as (
        _,
        root,
    ):
        configure_status, configure_payload, _ = _json_request(
            Request(
                f"{root}/api/v1/desktop-notifications/configure",
                data=json.dumps({"enabled": True}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        test_status, test_payload, _ = _json_request(
            Request(
                f"{root}/api/v1/desktop-notifications/test",
                data=json.dumps({"confirm": True}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
    assert configure_status == 409
    assert configure_payload["error"]["code"] == "desktop_notification_unavailable"
    assert test_status == 429
    assert test_payload["error"]["code"] == "desktop_notification_rate_limited"


def test_local_api_returns_cazatiburones_notifications_verbatim_and_read_only(
    tmp_path: Path,
) -> None:
    controller = AaplLocalController(
        _FakeRunner(),
        _FakeApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    state_path = tmp_path / "state" / "cazatiburones-notifications.json"
    store = _CountingCazatiburonesNotificationStore(state_path)
    base_time = datetime(2026, 1, 1, 12, tzinfo=UTC)
    activity_old = _cazatiburones_notification(family="activity", ordinal=1, created_at=base_time)
    institutional_old = _cazatiburones_notification(
        family="institutional", ordinal=2, created_at=base_time + timedelta(hours=1)
    )
    activity_new = _cazatiburones_notification(
        family="activity", ordinal=3, created_at=base_time + timedelta(hours=2)
    )
    institutional_new = _cazatiburones_notification(
        family="institutional", ordinal=4, created_at=base_time + timedelta(hours=3)
    )
    for item in (activity_old, institutional_old, activity_new, institutional_new):
        store.enqueue(item)
    store.acknowledge(activity_old.notification_id, recorded_at=base_time + timedelta(days=1))
    store.acknowledge(
        institutional_new.notification_id,
        recorded_at=base_time + timedelta(days=1, minutes=1),
    )
    store.load_calls = 0
    before_bytes = state_path.read_bytes()
    before_hash = hashlib.sha256(before_bytes).hexdigest()
    before_mtime_ns = state_path.stat().st_mtime_ns

    with _server(
        AaplLocalWebApplication(
            controller,
            None,
            cazatiburones_notification_store=store,
        )
    ) as (_, root):
        all_status, all_payload, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/notifications?limit=3")
        )
        activity_status, activity_payload, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/notifications?{urlencode({'family': 'activity'})}"
            )
        )
        institutional_status, institutional_payload, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/notifications?"
                f"{urlencode({'family': 'institutional'})}"
            )
        )

    assert all_status == 200
    assert all_payload["schema_version"] == "cazatiburones-notification-inbox-v1"
    assert all_payload["enabled"] is True
    assert all_payload["total"] == 4
    assert all_payload["returned"] == 3
    assert all_payload["pending_count"] == 2
    assert all_payload["truncated"] is True
    assert [entry["item"]["notification_id"] for entry in all_payload["items"]] == [
        str(institutional_new.notification_id),
        str(activity_new.notification_id),
        str(institutional_old.notification_id),
    ]
    assert {entry["item"]["family"] for entry in all_payload["items"]} == {
        "activity",
        "institutional",
    }
    assert all(key not in all_payload for key in ("aggregate", "score", "ranking"))

    expected_items = {
        str(item.notification_id): item.model_dump(mode="json")
        for item in (activity_old, institutional_old, activity_new, institutional_new)
    }
    for entry in all_payload["items"]:
        assert entry["item"] == expected_items[entry["item"]["notification_id"]]

    assert activity_status == 200
    assert activity_payload["total"] == 2
    assert activity_payload["returned"] == 2
    assert activity_payload["pending_count"] == 1
    assert activity_payload["truncated"] is False
    activity_entries = {
        entry["item"]["notification_id"]: entry for entry in activity_payload["items"]
    }
    assert set(entry["item"]["family"] for entry in activity_entries.values()) == {"activity"}
    assert activity_entries[str(activity_old.notification_id)]["status"] == "acknowledged"
    assert activity_entries[str(activity_new.notification_id)]["status"] == "pending"
    assert activity_entries[str(activity_new.notification_id)]["item"]["manager_cik"] is None

    assert institutional_status == 200
    assert institutional_payload["total"] == 2
    assert institutional_payload["returned"] == 2
    assert institutional_payload["pending_count"] == 1
    assert institutional_payload["truncated"] is False
    institutional_entries = {
        entry["item"]["notification_id"]: entry for entry in institutional_payload["items"]
    }
    assert set(entry["item"]["family"] for entry in institutional_entries.values()) == {
        "institutional"
    }
    assert institutional_entries[str(institutional_new.notification_id)]["status"] == (
        "acknowledged"
    )
    assert institutional_entries[str(institutional_new.notification_id)]["item"]["manager_cik"] == (
        "0001350694"
    )
    assert institutional_entries[str(institutional_new.notification_id)]["item"]["put_call"] == (
        "call"
    )

    assert store.load_calls == 3
    assert hashlib.sha256(state_path.read_bytes()).hexdigest() == before_hash
    assert state_path.read_bytes() == before_bytes
    assert state_path.stat().st_mtime_ns == before_mtime_ns
    assert not (tmp_path / "workspace").exists()


def test_local_api_rejects_cazatiburones_notification_mutations_and_invalid_queries(
    tmp_path: Path,
) -> None:
    controller = AaplLocalController(
        _FakeRunner(),
        _FakeApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    store = CazatiburonesNotificationStore(tmp_path / "state" / "notifications.json")
    web = AaplLocalWebApplication(
        controller,
        None,
        cazatiburones_notification_store=store,
    )

    invalid_queries = (
        "unsupported=value",
        "family=unknown",
        "limit=not-an-integer",
        "limit=0",
        "limit=201",
        "family=activity&family=institutional",
        "limit=1&limit=2",
    )
    with _server(web) as (_, root):
        for query in invalid_queries:
            status, payload, _ = _json_request(
                Request(f"{root}/api/v1/cazatiburones/notifications?{query}")
            )
            assert status == 400
            assert payload["error"]["code"] == "invalid_request"

        post_status, post_payload, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/notifications",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        acknowledge_status, acknowledge_payload, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/notifications/acknowledge",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )

    assert post_status == 404
    assert post_payload["error"]["code"] == "not_found"
    assert acknowledge_status == 404
    assert acknowledge_payload["error"]["code"] == "not_found"

    with _server(AaplLocalWebApplication(controller, None)) as (_, root):
        disabled_status, disabled, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/notifications")
        )
        disabled_invalid_status, disabled_invalid, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/notifications?limit=0")
        )

    assert disabled_status == 200
    assert disabled == {
        "schema_version": "cazatiburones-notification-inbox-v1",
        "enabled": False,
        "items": [],
        "total": 0,
        "pending_count": 0,
        "returned": 0,
        "truncated": False,
    }
    assert disabled_invalid_status == 400
    assert disabled_invalid["error"]["code"] == "invalid_request"


def test_local_service_injects_cazatiburones_outbox_without_reconciliation() -> None:
    source = (Path(__file__).parents[3] / "scripts" / "serve_investment_analyst.py").read_text(
        encoding="utf-8"
    )

    assert (
        "_CAZATIBURONES_NOTIFICATION_OUTBOX_STATE_FILE = "
        '"cazatiburones_notification_outbox_state_v1.json"'
    ) in source
    assert "cazatiburones_notification_store = CazatiburonesNotificationStore(" in source
    assert "state_root / _CAZATIBURONES_NOTIFICATION_OUTBOX_STATE_FILE" in source
    assert "cazatiburones_notification_store=cazatiburones_notification_store" in source
    assert "cazatiburones_notification_store.reconcile" not in source


def test_local_api_versions_rule_updates_and_rejects_stale_edits(tmp_path: Path) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    rule_path = tmp_path / "state" / "rules.json"
    rules = AnalyticalRuleRegistryStore(rule_path, INITIAL_ANALYTICAL_RULES)
    backtest = _FakeAnalyticalBacktest()

    with _server(
        AaplLocalWebApplication(
            controller,
            None,
            analytical_rule_store=rules,
            analytical_backtest=cast(AnalyticalBacktestService, backtest),
        )
    ) as (_, root):
        initial_status, initial, _ = _json_request(Request(f"{root}/api/screening-rules"))
        configuration = next(
            item
            for item in initial["configurations"]
            if item["rule"]["rule_id"] == "market.activity.relative-volume-review"
        )
        rule = configuration["rule"]
        payload = {
            "schema_version": "analytical-rule-configuration-update-v1",
            "rule_id": rule["rule_id"],
            "expected_fingerprint": configuration["fingerprint"],
            "state": "silent",
            "confirmations_required": 3,
            "cooldown_seconds": rule["cooldown_seconds"],
            "conditions": [
                {
                    "condition_id": rule["conditions"][0]["condition_id"],
                    "threshold": "2.0",
                    "exit_threshold": "1.6",
                }
            ],
        }
        changed_status, changed, _ = _json_request(
            Request(
                f"{root}/api/screening-rules/update",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        stale_status, stale, _ = _json_request(
            Request(
                f"{root}/api/screening-rules/update",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        final_status, final, _ = _json_request(Request(f"{root}/api/screening-rules"))
        replay_status, replay, _ = _json_request(
            Request(
                f"{root}/api/screening-backtest?"
                + urlencode(
                    {
                        "rule_id": rule["rule_id"],
                        "asset_id": "equity:us:mu",
                        "max_cuts": 80,
                    }
                )
            )
        )

    assert initial_status == 200
    assert initial["total_revisions"] == 0
    assert len(initial["configurations"]) == 7
    initial_by_id = {item["rule"]["rule_id"]: item for item in initial["configurations"]}
    assert set(initial_by_id) == {rule.rule_id for rule in INITIAL_ANALYTICAL_RULES}
    assert all(item["customized"] is False for item in initial["configurations"])
    assert (
        initial_by_id["market.technical.rsi-incremental-low-review"]["rule"]["conditions"][0][
            "algorithm_version"
        ]
        == "market-rsi-incremental-v2-decimal34"
    )
    assert (
        initial_by_id["market.technical.macd-incremental-positive-histogram-review"]["rule"][
            "conditions"
        ][0]["algorithm_version"]
        == "market-macd-incremental-v2-decimal34"
    )
    assert initial_by_id["market.technical.rsi-incremental-low-review"]["rule"]["state"] == "silent"
    assert changed_status == 200
    assert changed["changed"] is True
    assert changed["configuration"]["rule"]["rule_version"] == "1.0.local.1"
    assert stale_status == 409
    assert stale["error"]["code"] == "rule_conflict"
    assert final_status == 200
    assert final["total_revisions"] == 1
    assert replay_status == 200
    assert replay["asset_id"] == "equity:us:mu"
    assert backtest.requests[0].max_cuts == 80
    if not rule_path.is_relative_to("/mnt"):
        assert rule_path.stat().st_mode & 0o777 == 0o600


def test_local_api_audits_alert_inbox_transitions(tmp_path: Path) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    alerts = OperationalAlertStateStore(tmp_path / "state" / "alerts.json")
    definition = ScheduledJobDefinition(
        job_id="test:failed",
        provider="test-provider",
        domain=ScheduledJobDomain.CATALOG,
        data_frequency="daily",
    )
    completed_at = datetime(2026, 7, 29, 12, 2, tzinfo=UTC)
    OperationalAlertMonitor(
        alerts,
        clock=lambda: completed_at,
    )(
        ScheduledJobAttempt(
            attempt_id=UUID("00000000-0000-4000-8000-000000000999"),
            definition=definition,
            local_date=date(2026, 7, 29),
            scheduled_for=definition.scheduled_for(date(2026, 7, 29)),
            attempt_number=1,
            status=ScheduledJobAttemptStatus.FAILED,
            started_at=datetime(2026, 7, 29, 12, 1, tzinfo=UTC),
            completed_at=completed_at,
            failure=scheduled_job_failure(
                ScheduledJobFailureCategory.TRANSIENT_HTTP,
                "safe failure",
            ),
        )
    )
    alert_id = str(alerts.inbox().events[0].alert_id)

    with _server(AaplLocalWebApplication(controller, None, alerts)) as (_, root):
        transition_status, transition, _ = _json_request(
            Request(
                f"{root}/api/alerts/transition",
                data=json.dumps({"alert_id": alert_id, "status": "seen"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        inbox_status, inbox, _ = _json_request(Request(f"{root}/api/alerts?limit=10"))

    assert transition_status == 200
    assert transition["changed"] is True
    assert transition["event"]["status"] == "seen"
    assert inbox_status == 200
    assert inbox["events"][0]["status"] == "seen"
    assert alerts.status().new_count == 0
    assert len(alerts.load().transitions) == 1


def test_local_api_serves_and_refreshes_enabled_amd_fundamentals_independently(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    workspace = tmp_path / "workspace"
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=workspace,
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )

    with _server(AaplLocalWebApplication(controller, None)) as (_, root):
        query = urlencode(
            {
                "asset_id": "equity:us:amd",
                "known_at": "2026-07-16T15:46:09Z",
                "frequency": "annual",
            }
        )
        trend_status, trend, _ = _json_request(Request(f"{root}/api/fundamental-trend?{query}"))
        analysis_status, analysis, _ = _json_request(
            Request(f"{root}/api/fundamental-analysis?{query}")
        )
        refresh_status, refresh, _ = _json_request(
            Request(
                f"{root}/api/fundamental-refresh",
                data=json.dumps(
                    {
                        "asset_id": "equity:us:amd",
                        "frequency": "annual",
                        "requested_known_at": None,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )

    assert trend_status == 200
    assert trend["schema_version"] == "sec-fundamental-trend-v2"
    assert trend["asset_id"] == "equity:us:amd"
    assert analysis_status == 200
    assert analysis["schema_version"] == "sec-fundamental-analysis-v2"
    assert analysis["asset_id"] == "equity:us:amd"
    assert refresh_status == 200
    assert refresh["schema_version"] == "sec-issuer-fundamental-refresh-v1"
    assert refresh["asset_id"] == "equity:us:amd"
    assert application.trend_asset_ids == ["equity:us:amd"]
    assert application.analysis_asset_ids == ["equity:us:amd"]
    assert application.fundamental_refresh_requests[0].asset_id == "equity:us:amd"
    assert application.fundamental_refresh_locations[0].workspace == workspace.resolve()


def test_local_api_serves_fundamental_annual_horizons_with_strict_parameters(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    workspace = tmp_path / "workspace"
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=workspace,
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    metric_keys = (
        "fundamental.research.diluted_eps,"
        "fundamental.research.free_cash_flow,"
        "fundamental.research.return_on_assets_ending_balance"
    )

    with _server(AaplLocalWebApplication(controller, None)) as (_, root):
        query = urlencode(
            {
                "asset_id": "equity:us:amd",
                "known_at": "2026-10-29T19:47:00Z",
                "end_period_end": "2025-12-27",
                "metric_keys": metric_keys,
                "horizons": "3,5,10",
            }
        )
        status, payload, _ = _json_request(
            Request(f"{root}/api/fundamental-research-horizons?{query}")
        )
        unsupported = urlencode(
            {
                "asset_id": "equity:us:amd",
                "known_at": "2026-10-29T19:47:00Z",
                "end_period_end": "2025-12-27",
                "metric_keys": metric_keys,
                "frequency": "annual",
            }
        )
        unsupported_status, unsupported_payload, _ = _json_request(
            Request(f"{root}/api/fundamental-research-horizons?{unsupported}")
        )
        bad_horizon = urlencode(
            {
                "asset_id": "equity:us:amd",
                "known_at": "2026-10-29T19:47:00Z",
                "end_period_end": "2025-12-27",
                "metric_keys": metric_keys,
                "horizons": "4",
            }
        )
        bad_horizon_status, bad_horizon_payload, _ = _json_request(
            Request(f"{root}/api/fundamental-research-horizons?{bad_horizon}")
        )
        padded = urlencode(
            {
                "asset_id": "equity:us:amd",
                "known_at": "2026-10-29T19:47:00Z",
                "end_period_end": "2025-12-27",
                "metric_keys": (
                    "fundamental.research.free_cash_flow, fundamental.research.diluted_eps"
                ),
            }
        )
        padded_status, padded_payload, _ = _json_request(
            Request(f"{root}/api/fundamental-research-horizons?{padded}")
        )
        future_anchor = urlencode(
            {
                "asset_id": "equity:us:amd",
                "known_at": "2025-12-26T23:59:00Z",
                "end_period_end": "2025-12-27",
                "metric_keys": "fundamental.research.free_cash_flow",
            }
        )
        future_status, future_payload, _ = _json_request(
            Request(f"{root}/api/fundamental-research-horizons?{future_anchor}")
        )
        crypto_status, crypto_payload, _ = _json_request(
            Request(
                f"{root}/api/fundamental-research-horizons?"
                + urlencode(
                    {
                        "asset_id": "crypto:btc-usd",
                        "known_at": "2026-10-29T19:47:00Z",
                        "end_period_end": "2025-12-27",
                        "metric_keys": "fundamental.research.free_cash_flow",
                    }
                )
            )
        )

    assert status == 200
    assert payload["schema_version"] == "fundamental-annual-horizons-result-v1"
    assert payload["asset_id"] == "equity:us:amd"
    assert payload["request"]["end_period_end"] == "2025-12-27"
    assert payload["request"]["horizons"] == [3, 5, 10]
    assert payload["request"]["metric_keys"] == sorted(metric_keys.split(","))
    assert application.annual_horizon_asset_ids == ["equity:us:amd"]
    assert application.annual_horizon_requests[0].end_period_end == date(2025, 12, 27)
    assert application.annual_horizon_locations[0].workspace == workspace.resolve()
    assert unsupported_status == 400
    assert unsupported_payload["error"]["code"] == "invalid_request"
    assert bad_horizon_status == 400
    assert bad_horizon_payload["error"]["code"] == "invalid_request"
    assert padded_status == 400
    assert padded_payload["error"]["code"] == "invalid_request"
    assert future_status == 400
    assert future_payload["error"]["code"] == "invalid_request"
    assert crypto_status == 400
    assert crypto_payload["error"]["code"] == "invalid_request"


def test_read_caches_are_bounded_to_data_before_the_next_run_attempt(tmp_path: Path) -> None:
    runner = _FakeRunner()
    application = _FakeApplication()
    controller = AaplLocalController(
        runner,
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    chart_request = AaplMarketChartRequest(known_at=datetime(2026, 7, 16, tzinfo=UTC))
    btc_chart_request = CryptoSpotDailyMarketChartRequest(
        asset_id="crypto:btc-usd",
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
    )
    btc_intraday_chart_request = CryptoSpotIntradayChartRequest(
        asset_id="crypto:btc-usd",
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
        interval=IntradayInterval.MINUTE_5,
    )
    trend_request = AaplFundamentalTrendRequest(
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
        frequency=DataFrequency.QUARTERLY,
        period_limit=8,
    )
    research_request = AaplFundamentalResearchRequest(
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
        frequency=DataFrequency.QUARTERLY,
        limit=8,
    )
    run_payload: dict[str, object] = {
        "asset_id": "equity:us:aapl",
        "market_start": "2025-01-01",
        "market_end": "2026-07-15",
        "fundamental_frequency": "quarterly",
        "refresh_mode": "auto",
        "requested_known_at": None,
        "require_complete": True,
    }

    controller.listed_market_chart_request("equity:us:aapl", chart_request)
    controller.listed_market_chart_request("equity:us:aapl", chart_request)
    controller.crypto_spot_daily_market_chart_request(btc_chart_request)
    controller.crypto_spot_daily_market_chart_request(btc_chart_request)
    controller.btc_intraday_chart_request(btc_intraday_chart_request)
    controller.btc_intraday_chart_request(btc_intraday_chart_request)
    controller.fundamental_trend_request(trend_request, asset_id="equity:us:aapl")
    controller.fundamental_trend_request(trend_request, asset_id="equity:us:aapl")
    controller.fundamental_research_request(research_request, asset_id="equity:us:aapl")
    controller.fundamental_research_request(research_request, asset_id="equity:us:aapl")
    controller.fundamental_research_history_request(research_request, asset_id="equity:us:aapl")
    controller.fundamental_research_history_request(research_request, asset_id="equity:us:aapl")
    controller.fundamental_analysis_request(research_request, asset_id="equity:us:aapl")
    controller.fundamental_analysis_request(research_request, asset_id="equity:us:aapl")
    controller.run_payload(run_payload)
    controller.listed_market_chart_request("equity:us:aapl", chart_request)
    controller.crypto_spot_daily_market_chart_request(btc_chart_request)
    controller.btc_intraday_chart_request(btc_intraday_chart_request)
    controller.fundamental_trend_request(trend_request, asset_id="equity:us:aapl")
    controller.fundamental_research_request(research_request, asset_id="equity:us:aapl")
    controller.fundamental_research_history_request(research_request, asset_id="equity:us:aapl")
    controller.fundamental_analysis_request(research_request, asset_id="equity:us:aapl")

    assert len(application.listed_chart_requests) == 2
    assert len(application.crypto_chart_requests) == 1
    assert len(application.btc_intraday_chart_requests) == 1
    assert len(application.trend_requests) == 2
    assert len(application.research_requests) == 2
    assert len(application.research_history_requests) == 2
    assert len(application.analysis_requests) == 2
    assert len(runner.requests) == 1


def test_completed_aapl_run_invalidates_only_aapl_market_and_fundamental_caches(
    tmp_path: Path,
) -> None:
    runner = _FakeRunner()
    application = _FakeApplication()
    controller = AaplLocalController(
        runner,
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    known_at = datetime(2026, 7, 16, tzinfo=UTC)
    chart_request = AaplMarketChartRequest(known_at=known_at)
    trend_request = AaplFundamentalTrendRequest(
        known_at=known_at,
        frequency=DataFrequency.QUARTERLY,
        period_limit=8,
    )
    valuation_date = date(2026, 7, 16)
    aapl_valuation = CorporateValuationRequest(
        asset_id="equity:us:aapl", known_at=known_at, valuation_date=valuation_date
    )
    amd_valuation = CorporateValuationRequest(
        asset_id="equity:us:amd", known_at=known_at, valuation_date=valuation_date
    )
    run_payload: dict[str, object] = {
        "asset_id": "equity:us:aapl",
        "market_start": "2025-01-01",
        "market_end": "2026-07-15",
        "fundamental_frequency": "quarterly",
        "refresh_mode": "auto",
        "requested_known_at": None,
        "require_complete": True,
    }

    controller.listed_market_chart_request("equity:us:aapl", chart_request)
    controller.listed_market_chart_request("equity:us:amd", chart_request)
    controller.corporate_valuation_request(aapl_valuation)
    controller.corporate_valuation_request(amd_valuation)
    controller.fundamental_trend_request(trend_request, asset_id="equity:us:aapl")
    controller.fundamental_trend_request(trend_request, asset_id="equity:us:amd")
    controller.run_payload(run_payload)
    controller.listed_market_chart_request("equity:us:aapl", chart_request)
    controller.listed_market_chart_request("equity:us:amd", chart_request)
    controller.corporate_valuation_request(aapl_valuation)
    controller.corporate_valuation_request(amd_valuation)
    controller.fundamental_trend_request(trend_request, asset_id="equity:us:aapl")
    controller.fundamental_trend_request(trend_request, asset_id="equity:us:amd")

    assert application.listed_chart_requests == [
        ("equity:us:aapl", chart_request),
        ("equity:us:amd", chart_request),
        ("equity:us:aapl", chart_request),
    ]
    assert application.valuation_requests == [aapl_valuation, amd_valuation, aapl_valuation]
    assert application.trend_asset_ids == ["equity:us:aapl", "equity:us:amd", "equity:us:aapl"]


def test_fundamental_read_caches_are_isolated_by_sec_asset(tmp_path: Path) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    trend_request = AaplFundamentalTrendRequest(
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
        frequency=DataFrequency.ANNUAL,
        period_limit=5,
    )
    research_request = AaplFundamentalResearchRequest(
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
        frequency=DataFrequency.ANNUAL,
        limit=5,
    )

    for asset_id in ("equity:us:aapl", "equity:us:amd"):
        controller.fundamental_trend_request(trend_request, asset_id=asset_id)
        controller.fundamental_trend_request(trend_request, asset_id=asset_id)
        controller.fundamental_research_request(research_request, asset_id=asset_id)
        controller.fundamental_research_request(research_request, asset_id=asset_id)
        controller.fundamental_research_history_request(
            research_request,
            asset_id=asset_id,
        )
        controller.fundamental_research_history_request(
            research_request,
            asset_id=asset_id,
        )
        controller.fundamental_analysis_request(research_request, asset_id=asset_id)
        controller.fundamental_analysis_request(research_request, asset_id=asset_id)

    assert application.trend_asset_ids == ["equity:us:aapl", "equity:us:amd"]
    assert application.research_asset_ids == ["equity:us:aapl", "equity:us:amd"]
    assert application.research_history_asset_ids == ["equity:us:aapl", "equity:us:amd"]
    assert application.analysis_asset_ids == ["equity:us:aapl", "equity:us:amd"]


def test_local_api_rejects_cross_host_unsafe_content_and_invalid_payload() -> None:
    with _server(_ExplodingApplication()) as (server, root):
        host, port = server.server_address
        connection = http.client.HTTPConnection(host, port, timeout=5)
        connection.putrequest("GET", "/api/overview", skip_host=True)
        connection.putheader("Host", "attacker.example")
        connection.endheaders()
        invalid_host = connection.getresponse()
        invalid_host_payload = json.loads(invalid_host.read())
        connection.close()

        connection = http.client.HTTPConnection(host, port, timeout=5)
        connection.request(
            "POST",
            "/api/run",
            body=b"",
            headers={
                "Content-Type": "application/json",
                "Content-Length": "16385",
            },
        )
        oversized = connection.getresponse()
        oversized_payload = json.loads(oversized.read())
        connection.close()

        media_status, media, _ = _json_request(
            Request(
                f"{root}/api/run",
                data=b"{}",
                headers={"Content-Type": "text/plain"},
                method="POST",
            )
        )
        unexpected_status, unexpected, _ = _json_request(Request(f"{root}/api/overview"))

    assert invalid_host.status == 403
    assert invalid_host_payload["error"]["code"] == "invalid_host"
    assert oversized.status == 413
    assert oversized_payload["error"]["code"] == "request_too_large"
    assert media_status == 415
    assert media["error"]["code"] == "unsupported_media_type"
    assert unexpected_status == 500
    assert unexpected["error"]["message"] == "the local interface failed unexpectedly"
    assert "SECRET" not in json.dumps(unexpected)


def test_local_api_rejects_invalid_typed_run_without_calling_runner(tmp_path: Path) -> None:
    runner = _FakeRunner()
    controller = AaplLocalController(
        runner,
        _FakeApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )

    with _server(AaplLocalWebApplication(controller, None)) as (_, root):
        status, payload, _ = _json_request(
            Request(
                f"{root}/api/run",
                data=b'{"market_start":"2025-01-01"}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        duplicated_status, duplicated, _ = _json_request(
            Request(
                f"{root}/api/report?known_at=2026-07-16T15%3A46%3A09Z"
                "&known_at=2026-07-17T15%3A46%3A09Z"
                "&fundamental_frequency=quarterly"
            )
        )
        malformed_status, malformed, _ = _json_request(
            Request(
                f"{root}/api/run",
                data=b"{invalid",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        chart_status, chart, _ = _json_request(
            Request(
                f"{root}/api/market-chart?asset_id=equity%3Aus%3Aaapl"
                "&known_at=2026-07-16T15%3A46%3A09Z&period=6m&period=1y"
            )
        )
        chart_window_status, chart_window, _ = _json_request(
            Request(
                f"{root}/api/market-chart?asset_id=equity%3Aus%3Aaapl"
                "&known_at=2026-07-16T15%3A46%3A09Z"
                "&short_sma_window=50&long_sma_window=20"
            )
        )
        chart_interval_status, chart_interval, _ = _json_request(
            Request(
                f"{root}/api/market-chart?asset_id=equity%3Aus%3Aaapl"
                "&known_at=2026-07-16T15%3A46%3A09Z&interval=1h"
            )
        )
        chart_asset_status, chart_asset, _ = _json_request(
            Request(
                f"{root}/api/market-chart?known_at=2026-07-16T15%3A46%3A09Z&asset_id=crypto:eth-usd"
            )
        )
        intraday_interval_status, intraday_interval, _ = _json_request(
            Request(
                f"{root}/api/market-intraday?asset_id=crypto:btc-usd"
                "&known_at=2026-07-16T15%3A46%3A09Z&interval=1d"
            )
        )
        intraday_asset_status, intraday_asset, _ = _json_request(
            Request(
                f"{root}/api/market-intraday?"
                "asset_id=equity:us:aapl&known_at=2026-07-16T15%3A46%3A09Z&interval=5m"
            )
        )
        intraday_refresh_status, intraday_refresh, _ = _json_request(
            Request(
                f"{root}/api/market-intraday-refresh",
                data=b'{"asset_id":"crypto:btc-usd","hours":25,"requested_end":null}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        trend_status, trend, _ = _json_request(
            Request(
                f"{root}/api/fundamental-trend?asset_id=equity%3Aus%3Aaapl"
                "&known_at=2026-07-16T15%3A46%3A09Z&frequency=monthly"
            )
        )
        research_status, research, _ = _json_request(
            Request(
                f"{root}/api/fundamental-research?asset_id=equity%3Aus%3Aaapl"
                "&known_at=2026-07-16T15%3A46%3A09Z&frequency=monthly"
            )
        )
        history_status, history, _ = _json_request(
            Request(
                f"{root}/api/fundamental-research-history?asset_id=equity%3Aus%3Aaapl"
                "&known_at=2026-07-16T15%3A46%3A09Z&frequency=monthly"
            )
        )
        analysis_status, analysis, _ = _json_request(
            Request(
                f"{root}/api/fundamental-analysis?asset_id=equity%3Aus%3Aaapl"
                "&known_at=2026-07-16T15%3A46%3A09Z&frequency=monthly"
            )
        )
        cross_asset_status, cross_asset, _ = _json_request(
            Request(
                f"{root}/api/fundamental-analysis?"
                "asset_id=equity:us:b"
                "&known_at=2026-07-16T15%3A46%3A09Z"
                "&frequency=quarterly"
            )
        )
        fundamental_refresh_status, fundamental_refresh, _ = _json_request(
            Request(
                f"{root}/api/fundamental-refresh",
                data=(
                    b'{"asset_id":"equity:us:b","frequency":"quarterly","requested_known_at":null}'
                ),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )

    assert status == 400
    assert payload["error"]["code"] == "invalid_request"
    assert duplicated_status == 400
    assert duplicated["error"]["code"] == "invalid_request"
    assert malformed_status == 400
    assert malformed["error"]["code"] == "invalid_json"
    assert chart_status == 400
    assert chart["error"]["code"] == "invalid_request"
    assert chart_window_status == 400
    assert chart_window["error"]["code"] == "invalid_request"
    assert chart_interval_status == 400
    assert chart_interval["error"]["code"] == "invalid_request"
    assert chart_asset_status == 200
    assert chart_asset["schema_version"] == "crypto-spot-daily-market-chart-v1"
    assert intraday_interval_status == 400
    assert intraday_interval["error"]["code"] == "invalid_request"
    assert intraday_asset_status == 400
    assert intraday_asset["error"]["code"] == "invalid_request"
    assert intraday_refresh_status == 400
    assert intraday_refresh["error"]["code"] == "invalid_request"
    assert trend_status == 400
    assert trend["error"]["code"] == "invalid_request"
    assert research_status == 400
    assert research["error"]["code"] == "invalid_request"
    assert history_status == 400
    assert history["error"]["code"] == "invalid_request"
    assert analysis_status == 400
    assert analysis["error"]["code"] == "invalid_request"
    assert cross_asset_status == 400
    assert cross_asset["error"]["code"] == "invalid_request"
    assert fundamental_refresh_status == 400
    assert fundamental_refresh["error"]["code"] == "invalid_request"
    assert runner.requests == []


def test_omitted_asset_id_is_rejected_on_market_chart_intraday_and_fundamentals(
    tmp_path: Path,
) -> None:
    controller = AaplLocalController(
        _FakeRunner(),
        _FakeApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )

    with _server(AaplLocalWebApplication(controller, None)) as (_, root):
        requests = (
            f"{root}/api/market-chart?known_at=2026-07-16T15%3A46%3A09Z",
            f"{root}/api/market-intraday?known_at=2026-07-16T15%3A46%3A09Z&interval=5m",
            f"{root}/api/fundamental-trend?known_at=2026-07-16T15%3A46%3A09Z&frequency=quarterly",
            (
                f"{root}/api/fundamental-research?"
                "known_at=2026-07-16T15%3A46%3A09Z&frequency=quarterly"
            ),
            (
                f"{root}/api/fundamental-research-history?"
                "known_at=2026-07-16T15%3A46%3A09Z&frequency=annual"
            ),
            (
                f"{root}/api/fundamental-analysis?"
                "known_at=2026-07-16T15%3A46%3A09Z&frequency=quarterly"
            ),
        )
        for request in requests:
            status, payload, _ = _json_request(Request(request))
            assert status == 400
            assert payload["error"]["code"] == "invalid_request"
            assert payload["error"]["message"] == "asset_id is required"


def test_local_server_rejects_non_loopback_binding() -> None:
    with pytest.raises(ValueError, match="loopback"):
        AaplLocalHttpServer(
            ("0.0.0.0", 0),
            cast(AaplLocalWebApplication, _ExplodingApplication()),
        )


def test_compact_overview_does_not_wait_for_blocked_provider_writer(tmp_path: Path) -> None:
    entered = threading.Event()
    release = threading.Event()

    class _BlockedApplication(_FakeApplication):
        def refresh_crypto_spot_daily(
            self,
            request: CryptoSpotDailyRefreshRequest,
            *,
            location: StorageLocationRequest,
        ) -> CryptoSpotDailyRefreshSummary:
            entered.set()
            assert release.wait(timeout=2)
            return super().refresh_crypto_spot_daily(request, location=location)

    controller = AaplLocalController(
        _FakeRunner(),
        _BlockedApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    request = CryptoSpotDailyRefreshRequest(
        asset_id="crypto:btc-usd",
        market_start=date(2026, 7, 1),
        market_end=date(2026, 7, 2),
        requested_known_at=datetime(2026, 7, 3, tzinfo=UTC),
    )
    worker = threading.Thread(target=controller.crypto_spot_daily_refresh_request, args=(request,))
    worker.start()
    assert entered.wait(timeout=2)

    started = time.perf_counter()
    payload = AaplLocalWebApplication(controller, None).compact_overview()
    elapsed = time.perf_counter() - started
    release.set()
    worker.join(timeout=2)

    assert payload["schema_version"] == "operational-overview-snapshot-v1"
    assert elapsed < 0.1
    assert len(json.dumps(payload).encode("utf-8")) < 20 * 1024
    assert not worker.is_alive()


def test_versioned_manual_operation_api_enqueues_deduplicates_and_reports_status(
    tmp_path: Path,
) -> None:
    controller = AaplLocalController(
        _FakeRunner(),
        _FakeApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    queue = ManualOperationQueue(
        ManualOperationStateStore(tmp_path / "manual-operations.json"),
        web.execute_manual_operation,
    )
    web.set_manual_operations(queue)
    body = json.dumps(
        {
            "schema_version": "manual-operation-request-v1",
            "operation_kind": "market_daily",
            "payload": {
                "asset_id": "crypto:btc-usd",
                "market_start": "2026-07-01",
                "market_end": "2026-07-02",
                "refresh_mode": "auto",
                "requested_known_at": "2026-07-03T00:00:00Z",
            },
        }
    ).encode()

    with _server(web) as (_, root):
        first_status, first, _ = _json_request(
            Request(
                f"{root}/api/v1/manual-operations",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        second_status, second, _ = _json_request(
            Request(
                f"{root}/api/v1/manual-operations",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        overview_status, overview, _ = _json_request(Request(f"{root}/api/v1/overview"))
        completed = queue.run_next()
        status_code, status, _ = _json_request(
            Request(f"{root}/api/v1/manual-operations/{first['operation_id']}")
        )

    assert first_status == second_status == 202
    assert first["operation_id"] == second["operation_id"]
    assert first["status"] == "queued"
    assert overview_status == 200
    assert overview["queued_operation_count"] == 1
    assert completed is not None and completed.status.value == "succeeded"
    assert status_code == 200
    assert status["status"] == "succeeded"
    assert status["result"]["traceability_verified"] is True


def test_bootstrap_identity_is_explicit_and_queue_keeps_idempotence_dedup_recovery_and_one_writer(
    tmp_path: Path,
) -> None:
    runner = _FakeRunner()
    controller = AaplLocalController(
        runner,
        _FakeApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    state_path = tmp_path / "manual-operations.json"
    store = ManualOperationStateStore(state_path)
    queue = ManualOperationQueue(store, web.execute_manual_operation)
    web.set_manual_operations(queue)
    body = json.dumps(
        {
            "schema_version": "manual-operation-request-v1",
            "operation_kind": "complete_refresh",
            "payload": {
                "asset_id": "equity:us:aapl",
                "market_start": "2025-01-01",
                "market_end": "2026-07-15",
                "fundamental_frequency": "quarterly",
                "refresh_mode": "auto",
                "requested_known_at": None,
                "require_complete": True,
            },
        }
    ).encode()

    with _server(web) as (_, root):
        first_status, first, _ = _json_request(
            Request(
                f"{root}/api/v1/manual-operations",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        second_status, second, _ = _json_request(
            Request(
                f"{root}/api/v1/manual-operations",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )

    assert first_status == second_status == 202
    assert first["operation_id"] == second["operation_id"]
    assert first["request"]["payload"]["asset_id"] == "equity:us:aapl"
    assert queue.snapshot().queued_count == 1
    assert runner.requests == []

    queued = store.load().operations[0]
    interrupted = queued.model_copy(
        update={"status": ManualOperationStatus.RUNNING, "started_at": queued.submitted_at}
    )
    store.write(interrupted)

    resumed = ManualOperationQueue(
        ManualOperationStateStore(state_path),
        web.execute_manual_operation,
    )
    recovered = store.load().operations[0]
    completed = resumed.run_next()

    assert recovered.status is ManualOperationStatus.QUEUED
    assert recovered.recovery_count == 1
    assert completed is not None and completed.status is ManualOperationStatus.SUCCEEDED
    assert completed.operation_id == queued.operation_id
    assert completed.request.payload["asset_id"] == "equity:us:aapl"
    assert [request.asset_id for request in runner.requests] == ["equity:us:aapl"]
    assert len(store.load().operations) == 1
    assert resumed.run_next() is None
    assert len(runner.requests) == 1


def test_complete_refresh_for_a_non_apple_asset_fails_closed_at_the_local_seam(
    tmp_path: Path,
) -> None:
    runner = _FakeRunner()
    application = _FakeApplication()
    controller = AaplLocalController(
        runner,
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    state_path = tmp_path / "manual-operations.json"
    store = ManualOperationStateStore(state_path)
    queue = ManualOperationQueue(store, web.execute_manual_operation)
    web.set_manual_operations(queue)
    foreign_body = json.dumps(
        {
            "schema_version": "manual-operation-request-v1",
            "operation_kind": "complete_refresh",
            "payload": {
                "asset_id": "equity:us:amd",
                "market_start": "2025-01-01",
                "market_end": "2026-07-15",
                "fundamental_frequency": "quarterly",
                "refresh_mode": "auto",
                "require_complete": True,
            },
        }
    ).encode()

    with _server(web) as (_, root):
        enqueue_status, enqueued, _ = _json_request(
            Request(
                f"{root}/api/v1/manual-operations",
                data=foreign_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )

    assert enqueue_status == 202
    assert enqueued["request"]["payload"]["asset_id"] == "equity:us:amd"
    completed = queue.run_next()

    assert completed is not None and completed.status is ManualOperationStatus.FAILED
    assert runner.requests == []
    assert len(store.load().operations) == 1
    assert store.load().operations[0].failure is not None
    assert application.requests == []


def test_manual_result_preserves_aapl_schema_counts_and_only_explicit_evidence() -> None:
    result = _manual_operation_result(
        ManualOperationKind.COMPLETE_REFRESH,
        {
            "schema_version": "aapl-daily-run-state-v1",
            "effective_known_at": "2026-07-03T00:00:00Z",
            "overall_status": "partial",
            "counts": {
                "raw_records_created": 2,
                "raw_records_reused": 3,
                "observations_created": 5,
                "observations_reused": 7,
                "metric_results_created": 11,
                "metric_results_reused": 13,
                "diagnostics_created": 17,
                "diagnostics_reused": 19,
            },
            "traceability_verified": False,
        },
    )
    unevaluable = _manual_operation_result(
        ManualOperationKind.FUNDAMENTALS,
        {
            "schema_version": "sec-issuer-fundamental-refresh-v1",
            "metric_results_created": 1,
        },
    )

    assert result.result_schema_version == "aapl-daily-run-state-v1"
    assert result.created_count == 35
    assert result.reused_count == 42
    assert result.coverage_complete is False
    assert result.traceability_verified is False
    assert unevaluable.created_count == 1
    assert unevaluable.reused_count is None
    assert unevaluable.coverage_complete is None
    assert unevaluable.traceability_verified is None


def test_manual_operation_api_rejects_kind_payload_before_writing_state(tmp_path: Path) -> None:
    controller = AaplLocalController(
        _FakeRunner(),
        _FakeApplication(),
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    state_path = tmp_path / "manual-operations.json"
    web.set_manual_operations(
        ManualOperationQueue(
            ManualOperationStateStore(state_path),
            web.execute_manual_operation,
        )
    )
    body = json.dumps(
        {
            "schema_version": "manual-operation-request-v1",
            "operation_kind": "market_intraday",
            "payload": {
                "asset_id": "crypto:btc-usd",
                "hours": 12,
                "requested_end": "2026-07-03T00:00:00Z",
            },
        }
    ).encode()

    with _server(web) as (_, root):
        status, response, _ = _json_request(
            Request(
                f"{root}/api/v1/manual-operations",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )

    assert status == 400
    assert response["error"]["code"] == "invalid_request"
    assert not state_path.exists()


def test_market_comparison_api_accepts_repeated_assets_and_is_read_only(tmp_path: Path) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    query = urlencode(
        [
            ("asset_id", "equity:us:aapl"),
            ("asset_id", "equity:us:amd"),
            ("benchmark_id", "equity:us:aapl"),
            ("start", "2026-01-01"),
            ("end", "2026-02-01"),
            ("known_at", "2026-02-02T00:00:00Z"),
        ]
    )

    with _server(web) as (_, root):
        status, payload, _ = _json_request(Request(f"{root}/api/v1/market-comparison?{query}"))
        invalid_status, invalid, _ = _json_request(
            Request(
                f"{root}/api/v1/market-comparison?asset_id=equity%3Aus%3Aaapl"
                "&asset_id=equity%3Aus%3Aaapl&benchmark_id=equity%3Aus%3Aaapl"
                "&start=2026-01-01&end=2026-02-01&known_at=2026-02-02T00%3A00%3A00Z"
            )
        )

    assert status == 200
    assert payload["schema_version"] == "market-multi-asset-comparison-v1"
    assert application.comparison_requests[0].asset_ids == ("equity:us:aapl", "equity:us:amd")
    assert application.comparison_locations[0].workspace == tmp_path / "workspace"
    assert invalid_status == 400
    assert invalid["error"]["code"] == "invalid_request"


def test_daily_market_patterns_api_is_bounded_read_only_and_empty_safe(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    valid = urlencode(
        [
            ("asset_id", "equity:us:aapl"),
            ("start", "2026-01-01"),
            ("end", "2026-03-31"),
            ("known_at", "2026-04-01T00:00:00Z"),
        ]
    )

    with _server(web) as (_, root):
        status, payload, _ = _json_request(Request(f"{root}/api/v1/market-patterns?{valid}"))
        invalid_queries = {
            "missing": (
                "asset_id=equity%3Aus%3Aaapl&start=2026-01-01&known_at=2026-04-01T00%3A00%3A00Z"
            ),
            "duplicate": (
                "asset_id=equity%3Aus%3Aaapl&asset_id=equity%3Aus%3Aaapl"
                "&start=2026-01-01&end=2026-03-31&known_at=2026-04-01T00%3A00%3A00Z"
            ),
            "unknown": (
                "asset_id=equity%3Aus%3Aaapl&start=2026-01-01&end=2026-03-31"
                "&known_at=2026-04-01T00%3A00%3A00Z&extra=1"
            ),
            "inverted": (
                "asset_id=equity%3Aus%3Aaapl&start=2026-03-01&end=2026-01-01"
                "&known_at=2026-04-01T00%3A00%3A00Z"
            ),
            "future": (
                "asset_id=equity%3Aus%3Aaapl&start=2026-01-01&end=2026-04-02"
                "&known_at=2026-04-01T00%3A00%3A00Z"
            ),
            "unsupported": (
                "asset_id=equity%3Aus%3Amissing&start=2026-01-01&end=2026-03-31"
                "&known_at=2026-04-01T00%3A00%3A00Z"
            ),
        }
        failures = {
            name: _json_request(Request(f"{root}/api/v1/market-patterns?{query}"))
            for name, query in invalid_queries.items()
        }

    assert status == 200
    assert payload["schema_version"] == "daily-market-patterns-v1"
    assert payload["algorithm_version"] == "daily-market-patterns-v1-decimal34"
    assert payload["points"] == []
    assert payload["coverage"]["point_count"] == 0
    assert payload["limitations"]
    assert len(application.daily_pattern_requests) == 1
    request = application.daily_pattern_requests[0]
    assert request.asset_id == "equity:us:aapl"
    assert request.start_date == date(2026, 1, 1)
    assert request.end_date == date(2026, 3, 31)
    assert application.daily_pattern_locations[0].workspace == tmp_path / "workspace"
    assert not application.requests
    assert not application.comparison_requests
    assert not application.crypto_chart_requests
    assert not application.listed_chart_requests
    for name, (failure_status, failure, _) in failures.items():
        assert failure_status == 400, name
        assert failure["error"]["code"] == "invalid_request", name


def test_sec_document_timeline_endpoint_reuses_contract_verbatim(tmp_path: Path) -> None:
    application = _FakeApplication()
    entry = SecDocumentTimelineEntry(
        family="asset_document",
        revision_id=UUID("00000000-0000-0000-0000-000000000001"),
        asset_id="equity:us:aapl",
        filer_cik="0000320193",
        form="10-K",
        accession="0000320193-23-000106",
        document_name="aapl-20230930.htm",
        filing_date=date(2023, 11, 3),
        report_date=date(2023, 9, 30),
        accepted_at=datetime(2023, 11, 3, 21, 0, 15, tzinfo=UTC),
        available_at=datetime(2023, 11, 3, 21, 5, 0, tzinfo=UTC),
        content_sha256="a" * 64,
        content_size_bytes=1024,
        source_url="https://www.sec.gov/Archives/edgar/data/320193/000032019323000106/aapl-20230930.htm",
        is_amendment=False,
    )
    application.sec_document_timeline_result = SecDocumentTimelineResult(
        state="found",
        known_at=datetime(2026, 7, 16, 15, 47, tzinfo=UTC),
        entries=(entry,),
        matched_count=1,
        returned_count=1,
        legacy_records_excluded=0,
        truncated=False,
    )
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    query = urlencode(
        [
            ("asset_id", "equity:us:aapl"),
            ("known_at", "2026-07-16T15:47:00Z"),
            ("form", "10-K"),
            ("accession", "0000320193-23-000106"),
            ("available_from", "2023-01-01"),
            ("available_to", "2023-12-31"),
            ("limit", "10"),
        ]
    )

    with _server(web) as (_, root):
        status, payload, _ = _json_request(Request(f"{root}/api/v1/sec-document-timeline?{query}"))

    assert status == 200
    assert payload["state"] == "found"
    assert payload["known_at"] == "2026-07-16T15:47:00Z"
    assert payload["matched_count"] == 1
    assert payload["returned_count"] == 1
    assert payload["legacy_records_excluded"] == 0
    assert payload["truncated"] is False
    assert len(payload["entries"]) == 1
    assert payload["entries"][0]["accession"] == "0000320193-23-000106"
    assert payload["entries"][0]["form"] == "10-K"

    assert len(application.sec_document_timeline_queries) == 1
    recorded = application.sec_document_timeline_queries[0]
    assert recorded.asset_ids == ("equity:us:aapl",)
    assert recorded.known_at == datetime(2026, 7, 16, 15, 47, tzinfo=UTC)
    assert recorded.forms == ("10-K",)
    assert recorded.accession == "0000320193-23-000106"
    assert recorded.available_from == date(2023, 1, 1)
    assert recorded.available_to == date(2023, 12, 31)
    assert recorded.limit == 10
    assert application.sec_document_timeline_locations[0].workspace == tmp_path / "workspace"


def test_cazatiburones_declared_activity_endpoint_reuses_contract_verbatim_and_separates_families(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    metric = DescriptiveMetric(
        key="holdings_delta",
        status="available",
        value=Decimal("12500.50"),
    )
    insider_feature = DeclaredActivityFeatureSet(
        asset_id="equity:us:aapl",
        family="insider_transaction",
        participant_cik="0001234567",
        form="4",
        declared_nature="direct",
        security_title="Common Stock",
        table="non_derivative",
        event_date=date(2026, 7, 10),
        available_at=datetime(2026, 7, 11, 20, 0, tzinfo=UTC),
        revision_ids=("rev-1",),
        comparison_status="available",
        metrics=(metric,),
    )
    beneficial_feature = DeclaredActivityFeatureSet(
        asset_id="equity:us:aapl",
        family="beneficial_ownership",
        participant_cik="0009876543",
        form="SC 13D",
        declared_nature="beneficial",
        security_title="Common Stock",
        table="non_derivative",
        event_date=date(2026, 7, 5),
        available_at=datetime(2026, 7, 6, 20, 0, tzinfo=UTC),
        revision_ids=("rev-2",),
        comparison_status="available",
        metrics=(),
    )
    application.declared_activity_result = DeclaredActivityQueryResult(
        asset_id="equity:us:aapl",
        known_at=datetime(2026, 7, 16, 15, 47, tzinfo=UTC),
        insider_features=(insider_feature,),
        beneficial_features=(beneficial_feature,),
        total_statements=2,
        truncated=False,
    )
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        status, payload, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/declared-activity?asset_id=equity:us:aapl&known_at=2026-07-16T15:47:00Z"
            )
        )

    assert status == 200
    assert payload["asset_id"] == "equity:us:aapl"
    assert payload["known_at"] == "2026-07-16T15:47:00Z"
    assert len(payload["insider_features"]) == 1
    assert len(payload["beneficial_features"]) == 1
    assert payload["total_statements"] == 2
    assert payload["truncated"] is False

    # Insider and beneficial stay in separate structures
    assert "insider_features" in payload
    assert "beneficial_features" in payload
    assert payload["insider_features"][0]["family"] == "insider_transaction"
    assert payload["beneficial_features"][0]["family"] == "beneficial_ownership"

    # Decimal serialized without float conversion
    metric_val = payload["insider_features"][0]["metrics"][0]["value"]
    assert isinstance(metric_val, str)
    assert metric_val == "12500.50"

    # No arbitrary aggregate score, verdict, or ranking
    assert "score" not in payload
    assert "verdict" not in payload
    assert "ranking" not in payload
    assert "rating" not in payload
    assert "recommendation" not in payload

    assert application.declared_activity_requests[0] == (
        "equity:us:aapl",
        datetime(2026, 7, 16, 15, 47, tzinfo=UTC),
    )
    assert application.declared_activity_locations[0].workspace == tmp_path / "workspace"


def test_cazatiburones_institutional_observations_endpoint_is_asset_scoped_and_paginated(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    query = urlencode(
        [
            ("asset_id", "equity:us:aapl"),
            ("known_at", "2026-07-16T15:47:00Z"),
            ("manager_cik", "0001067983"),
            ("cusip", "037833100"),
            ("field_name", "sshPrnamt"),
            ("offset", "10"),
            ("limit", "50"),
        ]
    )

    with _server(web) as (_, root):
        status, payload, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/institutional-observations?{query}")
        )

    assert status == 200
    assert payload["observations"] == []
    assert payload["total_matching"] == 0
    assert payload["truncated"] is False

    assert len(application.institutional_observation_queries) == 1
    recorded = application.institutional_observation_queries[0]
    assert recorded.asset_id == "equity:us:aapl"
    assert recorded.known_at == datetime(2026, 7, 16, 15, 47, tzinfo=UTC)
    assert recorded.manager_cik == "0001067983"
    assert recorded.cusip == "037833100"
    assert recorded.field_name == "sshPrnamt"
    assert recorded.offset == 10
    assert recorded.limit == 50
    assert application.institutional_observation_locations[0].workspace == tmp_path / "workspace"


def test_cazatiburones_institutional_observations_summary_projection(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    query = urlencode(
        [
            ("asset_id", "equity:us:aapl"),
            ("known_at", "2026-07-16T15:47:00Z"),
            ("offset", "0"),
            ("limit", "200"),
            ("projection", "summary"),
        ]
    )
    with _server(web) as (_, root):
        status, payload, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/institutional-observations?{query}")
        )
    assert status == 200
    assert payload["schema_version"] == "institutional-observation-summary-v1"
    assert payload["observations"] == []
    assert payload["total_matching"] == 0
    assert payload["truncated"] is False
    assert len(application.institutional_observation_summary_queries) == 1
    assert application.institutional_observation_queries == []
    recorded = application.institutional_observation_summary_queries[0]
    assert recorded.asset_id == "equity:us:aapl"
    assert recorded.offset == 0
    assert recorded.limit == 200


def test_cazatiburones_institutional_observations_rejects_unknown_projection(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    with _server(web) as (_, root):
        query = urlencode(
            [
                ("asset_id", "equity:us:aapl"),
                ("known_at", "2026-07-16T15:47:00Z"),
                ("projection", "compact"),
            ]
        )
        status, payload, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/institutional-observations?{query}")
        )
        assert status == 400
        assert payload["error"]["code"] == "invalid_request"
        status, payload, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/institutional-observations"
                "?asset_id=equity:us:aapl&known_at=2026-07-16T15:47:00Z"
                "&projection=full&projection=summary"
            )
        )
        assert status == 400
        assert payload["error"]["code"] == "invalid_request"


def test_institutional_projection_is_part_of_the_read_cache_key(tmp_path: Path) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    query = InstitutionalObservationQuery(
        asset_id="equity:us:aapl",
        known_at=datetime(2026, 7, 16, 15, 47, tzinfo=UTC),
        offset=0,
        limit=10,
    )
    full = controller.cazatiburones_institutional_observations_request(query, projection="full")
    summary = controller.cazatiburones_institutional_observations_request(
        query, projection="summary"
    )
    controller.cazatiburones_institutional_observations_request(query, projection="full")
    assert isinstance(full, InstitutionalObservationQueryResult)
    assert isinstance(summary, InstitutionalObservationSummaryQueryResult)
    assert len(application.institutional_observation_queries) == 1
    assert len(application.institutional_observation_summary_queries) == 1


def test_cazatiburones_endpoints_reject_unsupported_parameters_and_missing_known_at(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        # 1. Unsupported parameters
        status, resp, _ = _json_request(
            Request(
                f"{root}/api/v1/sec-document-timeline?asset_id=equity:us:aapl&known_at=2026-07-16T15:47:00Z&extra_param=bad"
            )
        )
        assert status == 400
        assert resp["error"]["code"] == "invalid_request"
        assert len(resp["error"]["message"]) <= 500

        status, resp, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/declared-activity?asset_id=equity:us:aapl&known_at=2026-07-16T15:47:00Z&extra=1"
            )
        )
        assert status == 400
        assert resp["error"]["code"] == "invalid_request"

        status, resp, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/institutional-observations?asset_id=equity:us:aapl&known_at=2026-07-16T15:47:00Z&unsupported=1"
            )
        )
        assert status == 400
        assert resp["error"]["code"] == "invalid_request"

        # 2. Missing known_at
        status, resp, _ = _json_request(
            Request(f"{root}/api/v1/sec-document-timeline?asset_id=equity:us:aapl")
        )
        assert status == 400
        assert resp["error"]["code"] == "invalid_request"

        status, resp, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/declared-activity?asset_id=equity:us:aapl")
        )
        assert status == 400
        assert resp["error"]["code"] == "invalid_request"

        # 3. Naive datetime
        status, resp, _ = _json_request(
            Request(
                f"{root}/api/v1/sec-document-timeline?asset_id=equity:us:aapl&known_at=2026-07-16T15:47:00"
            )
        )
        assert status == 400
        assert resp["error"]["code"] == "invalid_request"

        # 4. SecDocumentTimelineApplicationError mapping
        def _failing_query(*_args: object, **_kwargs: object) -> SecDocumentTimelineResult:
            raise SecDocumentTimelineApplicationError("corrupt storage index")

        application.query_sec_document_timeline = _failing_query  # type: ignore[assignment]
        status, resp, _ = _json_request(
            Request(
                f"{root}/api/v1/sec-document-timeline?asset_id=equity:us:aapl&known_at=2026-07-16T15:47:00Z"
            )
        )
        assert status == 400
        assert resp["error"]["code"] == "invalid_request"


def test_cazatiburones_endpoints_reject_asset_without_sec_configuration(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        # crypto:btc-usd has no SEC configuration
        status, resp, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/declared-activity?asset_id=crypto:btc-usd&known_at=2026-07-16T15:47:00Z"
            )
        )
        assert status == 400
        assert resp["error"]["code"] == "invalid_request"
        assert "has no SEC configuration in catalog" in resp["error"]["message"]

        status, resp, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/institutional-observations?asset_id=crypto:btc-usd&known_at=2026-07-16T15:47:00Z"
            )
        )
        assert status == 400
        assert resp["error"]["code"] == "invalid_request"
        assert "has no SEC configuration in catalog" in resp["error"]["message"]

        status, resp, _ = _json_request(
            Request(
                f"{root}/api/v1/sec-document-timeline?asset_id=crypto:btc-usd&known_at=2026-07-16T15:47:00Z"
            )
        )
        assert status == 400
        assert resp["error"]["code"] == "invalid_request"
        assert "has no SEC configuration in catalog" in resp["error"]["message"]

        # unknown asset
        status, resp, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/declared-activity?asset_id=equity:us:nonexistent&known_at=2026-07-16T15:47:00Z"
            )
        )
        assert status == 400
        assert resp["error"]["code"] == "invalid_request"


def test_cazatiburones_endpoints_declare_absence_truncation_and_legacy_exclusion(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    application.sec_document_timeline_result = SecDocumentTimelineResult(
        state="missing",
        known_at=datetime(2026, 7, 16, 15, 47, tzinfo=UTC),
        entries=(),
        matched_count=0,
        returned_count=0,
        legacy_records_excluded=5,
        truncated=False,
    )
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        status, payload, _ = _json_request(
            Request(
                f"{root}/api/v1/sec-document-timeline?asset_id=equity:us:aapl&known_at=2026-07-16T15:47:00Z"
            )
        )

    assert status == 200
    assert payload["state"] == "missing"
    assert payload["matched_count"] == 0
    assert payload["returned_count"] == 0
    assert payload["legacy_records_excluded"] == 5
    assert payload["truncated"] is False
    assert payload["entries"] == []


def test_cazatiburones_endpoints_are_strictly_read_only_and_preserve_workspace(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        s1, _, _ = _json_request(
            Request(
                f"{root}/api/v1/sec-document-timeline?asset_id=equity:us:aapl&known_at=2026-07-16T15:47:00Z"
            )
        )
        s2, _, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/declared-activity?asset_id=equity:us:aapl&known_at=2026-07-16T15:47:00Z"
            )
        )
        s3, _, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/institutional-observations?asset_id=equity:us:aapl&known_at=2026-07-16T15:47:00Z"
            )
        )

    assert s1 == 200
    assert s2 == 200
    assert s3 == 200

    # No writes were triggered; only query lists populated
    assert len(application.fundamental_refresh_requests) == 0
    assert len(application.listed_refresh_requests) == 0
    assert len(application.requests) == 0


# =============================================================================
# REGRESSION PROBES REQUIRED BY WORK BLOCK SEC-CORPUS-21
# =============================================================================


def test_probe_contract_modification_attempt_fails() -> None:
    """Probe 1: Undeclared field or altered contract structure raises validation error."""
    now = datetime.now(UTC)
    with pytest.raises(ValidationError):
        SecDocumentTimelineQuery(
            known_at=now,
            asset_ids=("equity:us:aapl",),
            undeclared_field="illegal",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        DeclaredActivityQueryResult(
            asset_id="equity:us:aapl",
            known_at=now,
            insider_features=(),
            beneficial_features=(),
            total_statements=0,
            truncated=False,
            undeclared_field="illegal",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        InstitutionalObservationQuery(
            asset_id="equity:us:aapl",
            known_at=now,
            undeclared_field="illegal",  # type: ignore[call-arg]
        )


def test_probe_read_write_path_reachability_fails() -> None:
    """Probe 2: Read-write path reachability fails; only read-only paths are reachable."""
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=Path("/tmp/fake-workspace"),
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    # Calling any of the 3 endpoints never invokes write operations or write access modes
    web.sec_document_timeline(
        {"asset_id": ("equity:us:aapl",), "known_at": ("2026-07-16T15:47:00Z",)}
    )
    web.cazatiburones_declared_activity(
        {"asset_id": ("equity:us:aapl",), "known_at": ("2026-07-16T15:47:00Z",)}
    )
    web.cazatiburones_institutional_observations(
        {"asset_id": ("equity:us:aapl",), "known_at": ("2026-07-16T15:47:00Z",)}
    )

    # All recorded queries passed through read-only controller methods
    assert len(application.sec_document_timeline_queries) == 1
    assert len(application.declared_activity_requests) == 1
    assert len(application.institutional_observation_queries) == 1
    # Verify no mutation methods on application were called
    assert len(application.fundamental_refresh_requests) == 0


def test_probe_date_range_converted_to_half_open_fails() -> None:
    """Probe 3: Date range converted to half-open fails; dates remain inclusive date objects."""
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=Path("/tmp/fake-workspace"),
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    web.sec_document_timeline(
        {
            "asset_id": ("equity:us:aapl",),
            "known_at": ("2026-07-16T15:47:00Z",),
            "available_from": ("2026-01-01",),
            "available_to": ("2026-07-10",),
        }
    )

    query = application.sec_document_timeline_queries[0]
    # available_from and available_to must be exact date objects,
    # NOT converted to half-open timestamps
    assert isinstance(query.available_from, date)
    assert isinstance(query.available_to, date)
    assert query.available_from == date(2026, 1, 1)
    assert query.available_to == date(2026, 7, 10)
    # If erroneously converted to half-open, available_to would be date(2026, 7, 11)
    assert query.available_to != date(2026, 7, 11)
    assert not isinstance(query.available_to, datetime)


def test_probe_decimal_serialized_as_float_fails() -> None:
    """Probe 4: Decimal serialized as float fails; Decimal precision is preserved."""
    metric = DescriptiveMetric(
        key="holdings_delta",
        status="available",
        value=Decimal("123456789012345.6789"),
    )
    dumped = metric.model_dump(mode="json")
    serialized_json = json.dumps(dumped)

    # Must be serialized as exact string representation without float conversion
    assert isinstance(dumped["value"], str)
    assert dumped["value"] == "123456789012345.6789"
    # Ensure float conversion did not occur
    assert '"123456789012345.6789"' in serialized_json
    # Floats would lose precision or not be quoted
    assert not isinstance(dumped["value"], float)


def test_probe_merged_document_activity_families_fail() -> None:
    """Probe 5: Merged document/activity families fail; families must remain separate."""
    now = datetime.now(UTC)
    # DeclaredActivityQueryResult requires separate insider_features and beneficial_features tuples
    with pytest.raises(ValidationError):
        DeclaredActivityQueryResult(
            asset_id="equity:us:aapl",
            known_at=now,
            merged_features=(),  # type: ignore[call-arg]
            total_statements=0,
            truncated=False,
        )

    # SecDocumentTimelineEntry forbids cross-family leakage
    with pytest.raises(ValueError, match="asset_id is required for asset_document family"):
        SecDocumentTimelineEntry(
            family="asset_document",
            revision_id=UUID("00000000-0000-0000-0000-000000000001"),
            asset_id=None,  # Invalid: asset_document requires asset_id
            filer_cik="0000320193",
            form="10-K",
            accession="0000320193-23-000106",
            document_name="doc.htm",
            filing_date=date(2023, 11, 3),
            accepted_at=now,
            available_at=now,
            content_sha256="a" * 64,
            content_size_bytes=100,
            source_url="https://sec.gov/doc.htm",
            is_amendment=False,
        )


def test_probe_absence_emitted_as_zero_fails() -> None:
    """Probe 6: Absence emitted as zero fails; absent evidence is declared as missing."""
    now = datetime.now(UTC)
    # A "found" state with 0 entries violates contract
    with pytest.raises(ValueError, match="found result requires at least one matched entry"):
        SecDocumentTimelineResult(
            state="found",
            known_at=now,
            entries=(),
            matched_count=0,
            returned_count=0,
            truncated=False,
        )

    # A "missing" state with non-zero matched entries violates contract
    entry = SecDocumentTimelineEntry(
        family="asset_document",
        revision_id=UUID("00000000-0000-0000-0000-000000000001"),
        asset_id="equity:us:aapl",
        filer_cik="0000320193",
        form="10-K",
        accession="0000320193-23-000106",
        document_name="doc.htm",
        filing_date=date(2023, 11, 3),
        accepted_at=now,
        available_at=now,
        content_sha256="a" * 64,
        content_size_bytes=100,
        source_url="https://sec.gov/doc.htm",
        is_amendment=False,
    )
    with pytest.raises(ValueError, match="missing result cannot contain matched entries"):
        SecDocumentTimelineResult(
            state="missing",
            known_at=now,
            entries=(entry,),
            matched_count=1,
            returned_count=1,
            truncated=False,
        )


def test_probe_extra_endpoint_outside_the_three_fails(tmp_path: Path) -> None:
    """Probe 7: Extra endpoint outside the 3 fails; unapproved routes return 404."""
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        for unapproved_path in [
            "/api/v1/sec-document-timeline/aggregate",
            "/api/v1/cazatiburones/aggregate",
            "/api/v1/cazatiburones/score",
            "/api/v1/cazatiburones/rankings",
        ]:
            status, resp, _ = _json_request(Request(f"{root}{unapproved_path}"))
            assert status == 404
            assert resp["error"]["code"] == "not_found"


def _sample_coverage_result(request: UniverseCoverageRequest) -> UniverseCoverageResult:
    """Build one deterministic fixture spanning all six capability/evidence states."""
    aapl = UniverseCoverageAsset(
        asset_id="equity:us:aapl",
        symbol="AAPL",
        name="Apple Inc.",
        asset_class=AssetClass.EQUITY,
        exchange="NASDAQ",
        quote_currency="USD",
        market=UniverseMarketCoverage(
            capability=CoverageCapability.SUPPORTED,
            evidence=EvidenceState.PRESENT,
            source_id="alpaca-market-data:iex:aapl:daily-bars:adjustment-all",
            bar_count=252,
            candidate_versions=252,
            discarded_revisions=0,
        ),
        fundamentals=UniverseFundamentalCoverage(
            capability=CoverageCapability.SUPPORTED,
            evidence=EvidenceState.PRESENT,
            source_id="sec-edgar:aapl:companyfacts",
            source_periods=4,
            output_periods=4,
            metrics_returned=40,
        ),
        corporate_valuation=UniverseValuationCoverage(
            capability=CoverageCapability.SUPPORTED,
            evidence=EvidenceState.PRESENT,
            status="complete",
        ),
        bvl_registry=UniverseBvlRegistryCoverage(
            capability=CoverageCapability.NOT_APPLICABLE,
            evidence=EvidenceState.NOT_QUERIED,
        ),
        additional_capabilities_not_queried=(),
        limitations=("IEX market data is not consolidated SIP coverage",),
    )
    btc = UniverseCoverageAsset(
        asset_id="crypto:btc-usd",
        symbol="BTC-USD",
        name="Bitcoin",
        asset_class=AssetClass.CRYPTO,
        exchange="COINBASE",
        quote_currency="USD",
        market=UniverseMarketCoverage(
            capability=CoverageCapability.SUPPORTED,
            evidence=EvidenceState.MISSING,
            source_id="coinbase-exchange:btc-usd:daily-candles",
            bar_count=0,
            candidate_versions=0,
            discarded_revisions=0,
        ),
        fundamentals=UniverseFundamentalCoverage(
            capability=CoverageCapability.NOT_APPLICABLE,
            evidence=EvidenceState.NOT_QUERIED,
            source_periods=0,
            output_periods=0,
            metrics_returned=0,
        ),
        corporate_valuation=UniverseValuationCoverage(
            capability=CoverageCapability.NOT_APPLICABLE,
            evidence=EvidenceState.NOT_QUERIED,
        ),
        bvl_registry=UniverseBvlRegistryCoverage(
            capability=CoverageCapability.NOT_APPLICABLE,
            evidence=EvidenceState.NOT_QUERIED,
        ),
        additional_capabilities_not_queried=(),
        limitations=(),
    )
    bvl = UniverseCoverageAsset(
        asset_id="equity:pe:credicorp",
        symbol="BAP",
        name="Credicorp Ltd.",
        asset_class=AssetClass.EQUITY,
        exchange="BVL",
        quote_currency="PEN",
        market=UniverseMarketCoverage(
            capability=CoverageCapability.NOT_CONFIGURED,
            evidence=EvidenceState.NOT_QUERIED,
            bar_count=0,
            candidate_versions=0,
            discarded_revisions=0,
        ),
        fundamentals=UniverseFundamentalCoverage(
            capability=CoverageCapability.NOT_CONFIGURED,
            evidence=EvidenceState.NOT_QUERIED,
            source_periods=0,
            output_periods=0,
            metrics_returned=0,
        ),
        corporate_valuation=UniverseValuationCoverage(
            capability=CoverageCapability.NOT_CONFIGURED,
            evidence=EvidenceState.NOT_QUERIED,
        ),
        bvl_registry=UniverseBvlRegistryCoverage(
            capability=CoverageCapability.SUPPORTED,
            evidence=EvidenceState.MISSING,
            status="not_imported",
        ),
        additional_capabilities_not_queried=(),
        limitations=(),
    )
    return UniverseCoverageResult(
        catalog_version=7,
        catalog_sha256="b" * 64,
        request=request,
        assets=(btc, bvl, aapl),
    )


def _sample_universe_activity_result(
    request: CazatiburonesUniverseActivityRequest,
) -> CazatiburonesUniverseActivityResult:
    present = CazatiburonesUniverseActivityFamily(
        capability=CoverageCapability.SUPPORTED,
        evidence=EvidenceState.PRESENT,
        statements=2,
        latest_available_at=datetime(2026, 7, 15, tzinfo=UTC),
        latest_age_days=1,
    )
    missing = CazatiburonesUniverseActivityFamily(
        capability=CoverageCapability.SUPPORTED,
        evidence=EvidenceState.MISSING,
        statements=0,
    )
    not_configured = CazatiburonesUniverseActivityFamily(
        capability=CoverageCapability.NOT_CONFIGURED,
        evidence=EvidenceState.NOT_QUERIED,
        statements=0,
    )
    aapl = CazatiburonesUniverseActivityAsset(
        asset_id="equity:us:aapl",
        symbol="AAPL",
        name="Apple Inc.",
        insider=present,
        beneficial=missing,
        institutional=not_configured,
        limitations=("as-filed evidence only", "families remain independent"),
    )
    btc = CazatiburonesUniverseActivityAsset(
        asset_id="crypto:btc-usd",
        symbol="BTC-USD",
        name="Bitcoin",
        insider=not_configured,
        beneficial=not_configured,
        institutional=not_configured,
        limitations=("as-filed evidence only", "families remain independent"),
    )
    return CazatiburonesUniverseActivityResult(
        catalog_version=7,
        catalog_sha256="c" * 64,
        request=request,
        assets=(btc, aapl),
    )


def _assert_no_float(value: object) -> None:
    """Recursively assert no field in a JSON-shaped payload is a bare Python float."""
    if isinstance(value, float):
        raise AssertionError(f"unexpected float value in payload: {value!r}")
    if isinstance(value, dict):
        for item in value.values():
            _assert_no_float(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _assert_no_float(item)


def test_endpoint_returns_the_contract_verbatim_and_separates_the_three_families(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    request = CazatiburonesUniverseActivityRequest(
        known_at=datetime(2026, 7, 16, 15, 47, tzinfo=UTC),
        asset_ids=("crypto:btc-usd", "equity:us:aapl"),
    )
    application.universe_activity_result = _sample_universe_activity_result(request)
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )

    query = urlencode(
        [
            ("known_at", "2026-07-16T15:47:00Z"),
            ("asset_id", "equity:us:aapl"),
            ("asset_id", "crypto:btc-usd"),
        ]
    )
    with _server(AaplLocalWebApplication(controller, None)) as (_, root):
        status, payload, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/universe-activity?{query}")
        )

    assert status == 200
    assert payload["schema_version"] == "cazatiburones-universe-activity-v1"
    assets = cast(list[dict[str, object]], payload["assets"])
    aapl = next(item for item in assets if item["asset_id"] == "equity:us:aapl")
    assert set(aapl) == {
        "asset_id",
        "symbol",
        "name",
        "insider",
        "beneficial",
        "institutional",
        "limitations",
    }
    assert aapl["insider"]["evidence"] == "present"
    assert aapl["beneficial"]["evidence"] == "missing"
    assert aapl["institutional"]["evidence"] == "not_queried"
    for forbidden in ("total", "score", "verdict", "ranking", "recommendation"):
        assert forbidden not in json.dumps(payload)
    assert application.universe_activity_requests == [request]
    assert application.universe_activity_locations == [
        StorageLocationRequest(workspace=tmp_path / "workspace")
    ]


def test_endpoint_rejects_unsupported_parameters_missing_known_at_and_unknown_asset(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        unsupported_status, unsupported, _ = _json_request(
            Request(
                f"{root}/api/v1/cazatiburones/universe-activity?"
                f"{urlencode({'known_at': '2026-07-16T15:47:00Z', 'unsupported': 'x'})}"
            )
        )
        missing_status, missing, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/universe-activity?asset_id=equity%3Aus%3Aaapl")
        )
        unknown_query = urlencode(
            {"known_at": "2026-07-16T15:47:00Z", "asset_id": "equity:us:unknown"}
        )
        unknown_status, unknown, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/universe-activity?{unknown_query}")
        )

    assert unsupported_status == missing_status == unknown_status == 400
    assert unsupported["error"]["code"] == "invalid_request"
    assert missing["error"]["code"] == "invalid_request"
    assert unknown["error"]["code"] == "invalid_request"


def test_endpoint_serves_from_the_bounded_cache_and_invalidates_with_coverage(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    request = CazatiburonesUniverseActivityRequest(
        known_at=datetime(2026, 7, 16, 15, 47, tzinfo=UTC)
    )
    query = "known_at=2026-07-16T15%3A47%3A00Z"

    with _server(web) as (_, root):
        first_status, _first, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/universe-activity?{query}")
        )
        second_status, _second, _ = _json_request(
            Request(f"{root}/api/v1/cazatiburones/universe-activity?{query}")
        )

    assert first_status == second_status == 200
    assert len(application.universe_activity_requests) == 1
    controller.crypto_spot_daily_refresh_request(
        CryptoSpotDailyRefreshRequest(
            asset_id="crypto:btc-usd",
            market_start=date(2026, 7, 1),
            market_end=date(2026, 7, 15),
        )
    )
    controller.cazatiburones_universe_activity_request(request)
    assert len(application.universe_activity_requests) == 2

    for index in range(_MAX_READ_CACHE_ENTRIES):
        controller.cazatiburones_universe_activity_request(
            request.model_copy(update={"known_at": request.known_at + timedelta(hours=index + 1)})
        )
    controller.cazatiburones_universe_activity_request(request)
    assert len(application.universe_activity_requests) == 2 + _MAX_READ_CACHE_ENTRIES + 1


def test_universe_coverage_endpoint_reuses_contract_verbatim_and_separates_domains(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    sample_request = UniverseCoverageRequest(
        known_at=datetime(2026, 7, 16, 15, 47, tzinfo=UTC),
        market_start=date(2026, 1, 1),
        market_end=date(2026, 7, 15),
        fundamental_start=date(2020, 1, 1),
        fundamental_end=date(2026, 7, 15),
    )
    application.universe_coverage_result = _sample_coverage_result(sample_request)
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    query = urlencode(
        [
            ("known_at", "2026-07-16T15:47:00Z"),
            ("market_start", "2026-01-01"),
            ("market_end", "2026-07-15"),
            ("fundamental_start", "2020-01-01"),
            ("fundamental_end", "2026-07-15"),
        ]
    )

    with _server(web) as (_, root):
        status, payload, _ = _json_request(Request(f"{root}/api/v1/universe-coverage?{query}"))

    assert status == 200
    assert payload["schema_version"] == "universe-coverage-v1"
    assert payload["catalog_version"] == 7
    assert payload["catalog_sha256"] == "b" * 64
    assets = cast(list[dict[str, object]], payload["assets"])
    assert [item["asset_id"] for item in assets] == [
        "crypto:btc-usd",
        "equity:pe:credicorp",
        "equity:us:aapl",
    ]

    aapl_asset = assets[2]
    assert aapl_asset["market"]["capability"] == "supported"
    assert aapl_asset["market"]["evidence"] == "present"
    assert aapl_asset["fundamentals"]["capability"] == "supported"
    assert aapl_asset["fundamentals"]["evidence"] == "present"
    assert aapl_asset["corporate_valuation"]["capability"] == "supported"
    assert aapl_asset["corporate_valuation"]["evidence"] == "present"
    assert aapl_asset["bvl_registry"]["capability"] == "not_applicable"
    assert aapl_asset["bvl_registry"]["evidence"] == "not_queried"

    bvl_asset = assets[1]
    assert bvl_asset["market"]["capability"] == "not_configured"
    assert bvl_asset["market"]["evidence"] == "not_queried"
    assert bvl_asset["bvl_registry"]["capability"] == "supported"
    assert bvl_asset["bvl_registry"]["evidence"] == "missing"

    # Four domains stay separate: each asset carries exactly these four keyed sections,
    # never a combined total.
    for asset in assets:
        assert {"market", "fundamentals", "corporate_valuation", "bvl_registry"} <= set(asset)
        assert "total" not in asset
        assert "coverage_score" not in asset

    # No arbitrary aggregate score, verdict, or ranking anywhere in the response.
    for forbidden in ("score", "verdict", "ranking", "rating", "recommendation"):
        assert forbidden not in payload

    # No incidental float conversion anywhere in the serialized payload.
    _assert_no_float(payload)

    assert len(application.universe_coverage_requests) == 1
    recorded = application.universe_coverage_requests[0]
    assert recorded.known_at == datetime(2026, 7, 16, 15, 47, tzinfo=UTC)
    assert recorded.market_start == date(2026, 1, 1)
    assert recorded.market_end == date(2026, 7, 15)
    assert recorded.fundamental_start == date(2020, 1, 1)
    assert recorded.fundamental_end == date(2026, 7, 15)
    assert recorded.frequency == "annual"
    assert recorded.asset_ids == ()
    assert application.universe_coverage_locations[0].workspace == tmp_path / "workspace"


def test_universe_coverage_endpoint_governs_selection_by_known_at_and_keeps_range_inclusive(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    query = urlencode(
        [
            ("known_at", "2026-07-16T15:47:00Z"),
            ("market_start", "2026-01-01"),
            ("market_end", "2026-07-15"),
            ("fundamental_start", "2020-01-01"),
            ("fundamental_end", "2026-07-15"),
            ("frequency", "quarterly"),
            ("asset_id", "equity:us:amd"),
            ("asset_id", "equity:us:aapl"),
        ]
    )

    with _server(web) as (_, root):
        status, _payload, _ = _json_request(Request(f"{root}/api/v1/universe-coverage?{query}"))

    assert status == 200
    assert len(application.universe_coverage_requests) == 1
    recorded = application.universe_coverage_requests[0]
    assert recorded.known_at == datetime(2026, 7, 16, 15, 47, tzinfo=UTC)
    assert recorded.market_start == date(2026, 1, 1)
    assert recorded.market_end == date(2026, 7, 15)
    assert recorded.fundamental_start == date(2020, 1, 1)
    assert recorded.fundamental_end == date(2026, 7, 15)
    assert recorded.frequency == "quarterly"
    assert recorded.asset_ids == ("equity:us:aapl", "equity:us:amd")
    assert isinstance(recorded.market_start, date)
    assert isinstance(recorded.market_end, date)
    assert not isinstance(recorded.market_end, datetime)
    assert application.universe_coverage_locations[0].workspace == tmp_path / "workspace"


def test_universe_coverage_endpoint_rejects_market_end_not_fully_elapsed(tmp_path: Path) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    query = urlencode(
        [
            ("known_at", "2026-07-15T12:00:00Z"),
            ("market_start", "2026-07-01"),
            ("market_end", "2026-07-15"),
            ("fundamental_start", "2020-01-01"),
            ("fundamental_end", "2026-07-14"),
        ]
    )

    with _server(web) as (_, root):
        status, payload, _ = _json_request(Request(f"{root}/api/v1/universe-coverage?{query}"))

    assert status == 400
    assert payload["error"]["code"] == "invalid_request"
    assert len(application.universe_coverage_requests) == 0

    with pytest.raises(ValidationError, match="fully elapsed"):
        UniverseCoverageRequest(
            known_at=datetime(2026, 7, 15, 12, tzinfo=UTC),
            market_start=date(2026, 7, 1),
            market_end=date(2026, 7, 15),
            fundamental_start=date(2020, 1, 1),
            fundamental_end=date(2026, 7, 14),
        )


def test_universe_coverage_endpoint_rejects_unsupported_parameter_and_inverted_range(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)
    base = {
        "known_at": "2026-07-16T15:47:00Z",
        "market_start": "2026-01-01",
        "market_end": "2026-07-15",
        "fundamental_start": "2020-01-01",
        "fundamental_end": "2026-07-15",
    }

    with _server(web) as (_, root):
        unsupported_status, unsupported_payload, _ = _json_request(
            Request(f"{root}/api/v1/universe-coverage?{urlencode({**base, 'unsupported': 'x'})}")
        )
        inverted_status, inverted_payload, _ = _json_request(
            Request(
                f"{root}/api/v1/universe-coverage?"
                f"{urlencode({**base, 'market_start': '2026-07-15', 'market_end': '2026-01-01'})}"
            )
        )

    assert unsupported_status == 400
    assert unsupported_payload["error"]["code"] == "invalid_request"
    assert inverted_status == 400
    assert inverted_payload["error"]["code"] == "invalid_request"
    assert len(application.universe_coverage_requests) == 0


def test_universe_coverage_cache_respects_the_shared_bound_and_hits_on_repeat(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    base_request = UniverseCoverageRequest(
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
        market_start=date(2026, 1, 1),
        market_end=date(2026, 7, 15),
        fundamental_start=date(2020, 1, 1),
        fundamental_end=date(2026, 7, 15),
    )
    distinct_requests = [
        base_request.model_copy(update={"asset_ids": (f"equity:us:sym{index}",)})
        for index in range(DEFAULT_MAX_CACHE_ENTRIES + 1)
    ]

    controller.coverage_request(distinct_requests[0])
    controller.coverage_request(distinct_requests[0])
    assert len(application.universe_coverage_requests) == 1

    for request in distinct_requests[1:]:
        controller.coverage_request(request)
    assert len(application.universe_coverage_requests) == 1 + DEFAULT_MAX_CACHE_ENTRIES

    # The global signature cache is bounded; the oldest entry is evicted.
    controller.coverage_request(distinct_requests[0])
    assert len(application.universe_coverage_requests) == 2 + DEFAULT_MAX_CACHE_ENTRIES
    controller.coverage_request(distinct_requests[2])
    assert len(application.universe_coverage_requests) == 2 + DEFAULT_MAX_CACHE_ENTRIES


class _MutableSignatureApplication(_FakeApplication):
    def __init__(self) -> None:
        super().__init__()
        self.signature_salt = "a"
        self.signature_workspace = UUID("00000000-0000-4000-8000-000000000047")

    def read_dependency_signature(self, query, *, location):
        return ReadDependencySignature(
            workspace_id=self.signature_workspace,
            code_version="test",
            contract_version="test",
            catalog_version="0" * 64,
            endpoint=query.endpoint,
            arguments_digest=hashlib.sha256(query.model_dump_json().encode("utf-8")).hexdigest(),
            known_at=query.known_at,
            asset_ids=query.asset_ids,
            semantic_selection=query.family.value,
            dependencies=(
                ReadDependency(
                    kind=ReadDependencyKind.CATALOG,
                    dependency_id="content",
                    content_sha256=self.signature_salt * 64,
                ),
            ),
        )

    def read_composite_dependency_signature(self, queries, *, location):
        payload = "|".join(query.model_dump_json() for query in queries).encode("utf-8")
        return ReadDependencySignature(
            workspace_id=self.signature_workspace,
            code_version="test",
            contract_version="test",
            catalog_version="0" * 64,
            endpoint=queries[0].endpoint,
            arguments_digest=hashlib.sha256(payload).hexdigest(),
            known_at=queries[0].known_at,
            asset_ids=tuple(
                sorted({asset_id for query in queries for asset_id in query.asset_ids})
            ),
            semantic_selection=" | ".join(query.family.value for query in queries),
            dependencies=(
                ReadDependency(
                    kind=ReadDependencyKind.CATALOG,
                    dependency_id="content",
                    content_sha256=self.signature_salt * 64,
                ),
            ),
        )


def test_signature_cache_discards_new_data_and_workspace_generation(
    tmp_path: Path,
) -> None:
    application = _MutableSignatureApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    request = UniverseCoverageRequest(
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
        market_start=date(2026, 1, 1),
        market_end=date(2026, 7, 15),
        fundamental_start=date(2020, 1, 1),
        fundamental_end=date(2026, 7, 15),
    )
    controller.coverage_request(request)
    controller.coverage_request(request)
    assert len(application.universe_coverage_requests) == 1

    application.signature_salt = "b"
    controller.coverage_request(request)
    assert len(application.universe_coverage_requests) == 2

    application.signature_workspace = UUID("00000000-0000-4000-8000-000000000048")
    controller.coverage_request(request)
    assert len(application.universe_coverage_requests) == 3
    controller.coverage_request(request)
    assert len(application.universe_coverage_requests) == 3


def test_universe_coverage_cache_is_invalidated_after_a_completed_run(tmp_path: Path) -> None:
    runner = _FakeRunner()
    application = _FakeApplication()
    controller = AaplLocalController(
        runner,
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    request = UniverseCoverageRequest(
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
        market_start=date(2026, 1, 1),
        market_end=date(2026, 7, 15),
        fundamental_start=date(2020, 1, 1),
        fundamental_end=date(2026, 7, 15),
    )
    run_payload: dict[str, object] = {
        "asset_id": "equity:us:aapl",
        "market_start": "2025-01-01",
        "market_end": "2026-07-15",
        "fundamental_frequency": "quarterly",
        "refresh_mode": "auto",
        "requested_known_at": None,
        "require_complete": True,
    }

    controller.coverage_request(request)
    controller.coverage_request(request)
    assert len(application.universe_coverage_requests) == 1

    controller.run_payload(run_payload)
    controller.coverage_request(request)

    assert len(application.universe_coverage_requests) == 2
    assert len(runner.requests) == 1


def test_universe_coverage_cache_is_invalidated_after_any_domain_refresh(tmp_path: Path) -> None:
    """A refresh in any of the four coverage domains must not leave a stale cached matrix."""
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    request = UniverseCoverageRequest(
        known_at=datetime(2026, 7, 16, tzinfo=UTC),
        market_start=date(2026, 1, 1),
        market_end=date(2026, 7, 15),
        fundamental_start=date(2020, 1, 1),
        fundamental_end=date(2026, 7, 15),
    )
    refreshers = (
        lambda: controller.crypto_spot_daily_refresh_request(
            CryptoSpotDailyRefreshRequest(
                asset_id="crypto:btc-usd",
                market_start=date(2026, 6, 1),
                market_end=date(2026, 6, 30),
            )
        ),
        lambda: controller.crypto_spot_daily_refresh_request(
            CryptoSpotDailyRefreshRequest(
                asset_id="crypto:sol-usd",
                market_start=date(2026, 6, 1),
                market_end=date(2026, 6, 30),
            )
        ),
        lambda: controller.listed_market_refresh_request(
            ListedMarketRefreshRequest(
                asset_id="equity:us:amd",
                market_start=date(2026, 6, 1),
                market_end=date(2026, 6, 30),
            )
        ),
        lambda: controller.sec_fundamental_refresh_request(
            SecIssuerFundamentalRefreshRequest(
                asset_id="equity:us:amd",
                frequency=DataFrequency.QUARTERLY,
            )
        ),
        lambda: controller.bvl_registry_refresh_request(BvlRegistryRefreshRequest()),
    )

    # Populate the cache once: this is the only cache miss not caused by a refresh below.
    controller.coverage_request(request)
    expected_backend_calls = 1
    assert len(application.universe_coverage_requests) == expected_backend_calls

    for refresh in refreshers:
        # Immediately before its own refresh, the matrix is still served from cache.
        controller.coverage_request(request)
        assert len(application.universe_coverage_requests) == expected_backend_calls

        refresh()

        # Every domain refresh must force exactly one new backend call afterward.
        controller.coverage_request(request)
        expected_backend_calls += 1
        assert len(application.universe_coverage_requests) == expected_backend_calls

    assert len(application.crypto_refresh_requests) == 2
    assert len(application.listed_refresh_requests) == 1
    assert len(application.fundamental_refresh_requests) == 1
    assert len(application.bvl_refresh_requests) == 1


def test_probe_universe_coverage_contract_modification_attempt_fails() -> None:
    """Probe 8: Undeclared field on the coverage contract fails."""
    now = datetime(2026, 7, 16, 15, 47, tzinfo=UTC)
    with pytest.raises(ValidationError):
        UniverseCoverageRequest(
            known_at=now,
            market_start=date(2026, 1, 1),
            market_end=date(2026, 7, 15),
            fundamental_start=date(2020, 1, 1),
            fundamental_end=date(2026, 7, 15),
            undeclared_field="illegal",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        UniverseCoverageAsset(
            asset_id="equity:us:aapl",
            symbol="AAPL",
            name="Apple Inc.",
            asset_class=AssetClass.EQUITY,
            exchange="NASDAQ",
            quote_currency="USD",
            market=UniverseMarketCoverage(
                capability=CoverageCapability.SUPPORTED,
                evidence=EvidenceState.PRESENT,
                bar_count=0,
                candidate_versions=0,
                discarded_revisions=0,
            ),
            fundamentals=UniverseFundamentalCoverage(
                capability=CoverageCapability.NOT_APPLICABLE,
                evidence=EvidenceState.NOT_QUERIED,
                source_periods=0,
                output_periods=0,
                metrics_returned=0,
            ),
            corporate_valuation=UniverseValuationCoverage(
                capability=CoverageCapability.NOT_APPLICABLE,
                evidence=EvidenceState.NOT_QUERIED,
            ),
            bvl_registry=UniverseBvlRegistryCoverage(
                capability=CoverageCapability.NOT_APPLICABLE,
                evidence=EvidenceState.NOT_QUERIED,
            ),
            additional_capabilities_not_queried=(),
            limitations=(),
            total_score=Decimal("1"),  # type: ignore[call-arg]
        )


def test_probe_universe_coverage_read_write_path_reachability_fails(tmp_path: Path) -> None:
    """Probe 9: Universe coverage never reaches a write path; only GET is registered."""
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    web.universe_coverage(
        {
            "known_at": ("2026-07-16T15:47:00Z",),
            "market_start": ("2026-01-01",),
            "market_end": ("2026-07-15",),
            "fundamental_start": ("2020-01-01",),
            "fundamental_end": ("2026-07-15",),
        }
    )
    assert len(application.universe_coverage_requests) == 1
    assert len(application.fundamental_refresh_requests) == 0
    assert len(application.listed_refresh_requests) == 0
    assert len(application.crypto_refresh_requests) == 0

    with _server(web) as (_, root):
        status, payload, _ = _json_request(
            Request(
                f"{root}/api/v1/universe-coverage",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )

    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_probe_universe_coverage_extra_endpoint_fails(tmp_path: Path) -> None:
    """Probe 10: No endpoint beyond the one added exists for universe coverage."""
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    with _server(web) as (_, root):
        for unapproved_path in [
            "/api/v1/universe-coverage/aggregate",
            "/api/v1/universe-coverage/score",
            "/api/v1/universe-coverage/ranking",
        ]:
            status, resp, _ = _json_request(Request(f"{root}{unapproved_path}"))
            assert status == 404
            assert resp["error"]["code"] == "not_found"


def test_chart_read_path_covers_aapl_amd_tsm_spy_and_btc_without_a_per_asset_branch(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    descriptors = {item.asset_id: item for item in controller.market_assets().assets}
    listed_asset_ids = ("equity:us:aapl", "equity:us:amd", "equity:us:tsm", "etf:us:spy")

    with _server(AaplLocalWebApplication(controller, None)) as (_, root):
        for asset_id in (*listed_asset_ids, "crypto:btc-usd"):
            descriptor = descriptors[asset_id]
            status, chart, _ = _json_request(
                Request(
                    f"{root}/api/market-chart?"
                    + urlencode({"asset_id": asset_id, "known_at": "2026-07-16T15:46:09Z"})
                )
            )
            assert status == 200
            assert chart["asset_id"] == asset_id
            assert chart["schema_version"] == descriptor.chart_schema_version
            if asset_id != "crypto:btc-usd":
                assert chart["source_id"] == descriptor.source_id
                assert chart["volume_unit"] == descriptor.volume_unit == "shares"

    assert descriptors["equity:us:aapl"].chart_schema_version == "listed-market-chart-v1"
    assert [asset_id for asset_id, _ in application.listed_chart_requests] == list(listed_asset_ids)
    assert len(application.crypto_chart_requests) == 1
    assert application.crypto_chart_requests[0].asset_id == "crypto:btc-usd"
    assert not hasattr(AaplLocalController, "btc_market_chart_request")
    assert not hasattr(AaplLocalController, "market_chart_request")


def test_intraday_read_path_forwards_the_validated_asset_id_instead_of_discarding_it(
    tmp_path: Path,
) -> None:
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    web = AaplLocalWebApplication(controller, None)

    payload = web.market_intraday(
        {
            "asset_id": ("crypto:btc-usd",),
            "known_at": ("2026-07-16T15:46:00Z",),
            "interval": ("5m",),
        }
    )

    assert application.btc_intraday_chart_requests[0].asset_id == "crypto:btc-usd"
    assert payload["asset_id"] == "crypto:btc-usd"
    assert payload["schema_version"] == "crypto-spot-intraday-chart-v1"


def test_coinbase_scheduler_has_no_per_asset_branch_and_routes_btc_through_the_generic_path() -> (
    None
):
    source = (
        Path(local_web_module.__file__).resolve().parent / "local_schedule_jobs.py"
    ).read_text(encoding="utf-8")

    assert 'descriptor.asset_id == "crypto:btc-usd"' not in source
    assert "btc_market_refresh_request" not in source
    assert "crypto_spot_daily_refresh_request" in source


def test_static_ui_is_byte_identical_and_descriptor_and_response_schema_versions_still_agree(
    tmp_path: Path,
) -> None:
    static_dir = Path(local_web_module.__file__).resolve().parent / "static"
    application = _FakeApplication()
    controller = AaplLocalController(
        _FakeRunner(),
        application,
        workspace=tmp_path / "workspace",
        alpaca_credentials=AlpacaCredentials(api_key="test-key", secret_key="test-secret"),
        sec_identity=SecEdgarIdentity("Investment Analyst tests@example.com"),
    )
    descriptors = {item.asset_id: item for item in controller.market_assets().assets}

    with _server(AaplLocalWebApplication(controller, None)) as (_, root):
        for route, (filename, _) in _ASSETS.items():
            with urlopen(f"{root}{route}", timeout=5) as response:
                assert response.read() == (static_dir / filename).read_bytes()
        for asset_id in (
            "equity:us:aapl",
            "equity:us:amd",
            "equity:us:tsm",
            "etf:us:spy",
            "crypto:btc-usd",
        ):
            status, chart, _ = _json_request(
                Request(
                    f"{root}/api/market-chart?"
                    + urlencode({"asset_id": asset_id, "known_at": "2026-07-16T15:46:09Z"})
                )
            )
            assert status == 200
            assert chart["schema_version"] == descriptors[asset_id].chart_schema_version

    analysis_javascript = (static_dir / "app-analysis.js").read_text(encoding="utf-8")
    assert "chart.schema_version !== expectedSchemaVersion" in analysis_javascript
    assert "chart.schema_version," in analysis_javascript
    assert "basis_evidence" in analysis_javascript
    assert "valuationBasisEvidenceText" in analysis_javascript
    assert "source_sha256" in analysis_javascript
    for asset_id in ("equity:us:tsm", "equity:us:bvn"):
        assert f'asset_id === "{asset_id}"' not in analysis_javascript
    for filename, _ in _ASSETS.values():
        assert "aapl-market-chart-v5" not in (static_dir / filename).read_text(encoding="utf-8")
