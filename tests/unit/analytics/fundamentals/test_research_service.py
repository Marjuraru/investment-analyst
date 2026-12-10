"""Tests for the read-only point-in-time fundamental research engine."""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from investment_analyst.analytics.fundamentals.analysis_service import (
    SecIssuerFundamentalAnalysisService,
)
from investment_analyst.analytics.fundamentals.research_history_service import (
    SecIssuerFundamentalResearchHistoryService,
)
from investment_analyst.analytics.fundamentals.research_models import (
    AaplFundamentalResearchRequest,
    AaplFundamentalResearchResult,
)
from investment_analyst.analytics.fundamentals.research_service import (
    AaplFundamentalResearchService,
    AmbiguousFundamentalResearchRevisionError,
    MalformedFundamentalResearchObservationError,
    SecIssuerFundamentalResearchService,
)
from investment_analyst.core.models import (
    AssetClass,
    DataFrequency,
    DataQuality,
    NormalizedObservation,
    SourceReference,
)
from investment_analyst.providers.asset_config import (
    SecAccountingStandard,
    SecAssetConfiguration,
)
from investment_analyst.providers.fundamentals.sec_companyfacts_normalizer import (
    GENERIC_TRANSFORMATION_VERSION,
)
from investment_analyst.providers.fundamentals.sec_fact_models import (
    ASSET_ID,
    COMPANYFACTS_SOURCE_ID,
    DEI_SHARES_TRANSFORMATION_VERSION,
    DEI_TAXONOMY,
    REVENUE_ALIAS_TRANSFORMATION_VERSION,
    TRANSFORMATION_VERSION,
    SecFactPeriodType,
    get_sec_fact_definition,
)

_KNOWN_AT = datetime(2026, 1, 1, tzinfo=UTC)
_PERIOD_END = date(2025, 9, 27)
_AVAILABLE_AT = datetime(2025, 10, 31, 20, tzinfo=UTC)
_VALUES = {
    "fundamental.revenue": "1000",
    "fundamental.net_income": "200",
    "fundamental.assets": "2000",
    "fundamental.stockholders_equity": "800",
    "fundamental.diluted_earnings_per_share": "5.25",
    "fundamental.weighted_average_diluted_shares": "100",
    "fundamental.shares_outstanding": "95",
    "fundamental.gross_profit": "400",
    "fundamental.operating_income": "250",
    "fundamental.operating_cash_flow": "300",
    "fundamental.capital_expenditures": "100",
    "fundamental.share_based_compensation": "20",
    "fundamental.dividends_paid": "30",
    "fundamental.share_repurchases": "120",
    "fundamental.research_and_development": "80",
    "fundamental.selling_general_and_administrative": "60",
    "fundamental.cash_and_cash_equivalents": "200",
    "fundamental.current_assets": "500",
    "fundamental.current_liabilities": "250",
    "fundamental.commercial_paper": "50",
    "fundamental.long_term_debt_current": "20",
    "fundamental.long_term_debt_noncurrent": "180",
    "fundamental.marketable_securities_current": "100",
    "fundamental.marketable_securities_noncurrent": "50",
    "fundamental.interest_expense": "25",
    "fundamental.income_before_tax": "250",
    "fundamental.income_tax_expense": "50",
    "fundamental.property_plant_and_equipment_net": "400",
    "fundamental.operating_lease_liability_current": "10",
    "fundamental.operating_lease_liability_noncurrent": "40",
    "fundamental.finance_lease_liability_current": "5",
    "fundamental.finance_lease_liability_noncurrent": "15",
}


class _ObservationRepository:
    def __init__(self, observations: list[NormalizedObservation]) -> None:
        self._observations = observations
        self.calls = 0
        self.hydrated = 0

    def list(
        self,
        *,
        asset_id: str | None = None,
        source_id: str | None = None,
        field_names: object | None = None,
        frequency: DataFrequency | None = None,
        quality: DataQuality | None = None,
        available_to: datetime | None = None,
        period_end_from: date | None = None,
        period_end_to: date | None = None,
    ) -> list[NormalizedObservation]:
        self.calls += 1
        rows = [
            item
            for item in self._observations
            if (asset_id is None or item.asset_id == asset_id)
            and (source_id is None or item.source.source_id == source_id)
            and (
                field_names is None or item.field_name in set(field_names)  # type: ignore[arg-type]
            )
            and (frequency is None or item.frequency is frequency)
            and (quality is None or item.quality is quality)
            and (available_to is None or item.available_at <= available_to)
            and (
                period_end_from is None
                or (item.period_end is not None and item.period_end.date() >= period_end_from)
            )
            and (
                period_end_to is None
                or (item.period_end is not None and item.period_end.date() <= period_end_to)
            )
        ]
        self.hydrated += len(rows)
        return rows


class _ForbiddenRawRepository:
    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"raw repository access is forbidden: {name}")


class _Storage:
    def __init__(self, observations: list[NormalizedObservation]) -> None:
        self.observations = _ObservationRepository(observations)
        self.raw_records = _ForbiddenRawRepository()
        self.is_open = True

    def require_open(self) -> None:
        assert self.is_open


def _observation(
    field_name: str,
    value: str,
    *,
    period_end: date = _PERIOD_END,
    available_at: datetime = _AVAILABLE_AT,
    observation_id: UUID | None = None,
    raw_record_id: UUID | None = None,
    unit: str | None = None,
    record_key_updates: dict[str, object] | None = None,
    asset_id: str = ASSET_ID,
    source_id: str = COMPANYFACTS_SOURCE_ID,
    taxonomy: str | None = None,
    tag: str | None = None,
    transformation_version: str = TRANSFORMATION_VERSION,
    frequency: DataFrequency = DataFrequency.ANNUAL,
) -> NormalizedObservation:
    definition = (
        get_sec_fact_definition(field_name, taxonomy=taxonomy)
        if taxonomy is not None
        else get_sec_fact_definition(field_name)
    )
    resolved_unit = unit or definition.unit
    raw_id = raw_record_id or uuid4()
    period_start = (
        datetime.combine(
            period_end - timedelta(days=363),
            datetime.min.time(),
            tzinfo=UTC,
        )
        if definition.period_type is SecFactPeriodType.DURATION
        else None
    )
    key: dict[str, object] = {
        "accession_number": "0000320193-25-000001",
        "taxonomy": definition.taxonomy,
        "tag": tag or definition.tag,
        "unit": resolved_unit,
        "period": period_end.isoformat(),
        "companyfacts_record_id": str(raw_id),
        "submissions_record_id": str(uuid4()),
        "form": "10-K",
        "fiscal_year": "2025",
        "fiscal_period": "FY",
    }
    if record_key_updates:
        key.update(record_key_updates)
    return NormalizedObservation(
        observation_id=observation_id or uuid4(),
        raw_record_id=raw_id,
        asset_id=asset_id,
        field_name=field_name,
        value=Decimal(value),
        unit=resolved_unit,
        frequency=frequency,
        observed_at=datetime.combine(period_end, datetime.min.time(), tzinfo=UTC),
        period_start=period_start,
        period_end=datetime.combine(period_end, datetime.min.time(), tzinfo=UTC),
        available_at=available_at,
        normalized_at=max(available_at, datetime(2025, 11, 1, tzinfo=UTC)),
        source=SourceReference(
            source_id=source_id,
            record_key=json.dumps(key, separators=(",", ":"), sort_keys=True),
            retrieved_at=max(available_at, datetime(2025, 11, 1, tzinfo=UTC)),
        ),
        quality=DataQuality.VALID,
        transformation_version=transformation_version,
    )


def _request(
    known_at: datetime = _KNOWN_AT,
    *,
    start: date | None = None,
    end: date | None = None,
    limit: int | None = None,
) -> AaplFundamentalResearchRequest:
    return AaplFundamentalResearchRequest(
        known_at=known_at,
        frequency=DataFrequency.ANNUAL,
        start_period_end=start,
        end_period_end=end,
        limit=limit,
    )


def _metric_values(result: object) -> dict[str, Decimal]:
    periods = result.periods
    return {item.metric_key: item.value for item in periods[0].metrics}


def test_all_published_formulas_use_exact_traceable_inputs() -> None:
    observations = [_observation(field_name, value) for field_name, value in _VALUES.items()]
    storage = _Storage(observations)

    result = AaplFundamentalResearchService(storage).query(_request())  # type: ignore[arg-type]
    values = _metric_values(result)

    assert values == {
        "fundamental.research.asset_turnover": Decimal("0.5"),
        "fundamental.research.capex_to_operating_cash_flow": Decimal(
            "0.3333333333333333333333333333333333"
        ),
        "fundamental.research.cash_ratio": Decimal("0.8"),
        "fundamental.research.current_financial_debt": Decimal("70"),
        "fundamental.research.current_financial_debt_share": Decimal("0.28"),
        "fundamental.research.current_ratio": Decimal("2"),
        "fundamental.research.diluted_eps": Decimal("5.25"),
        "fundamental.research.diluted_shares": Decimal("100"),
        "fundamental.research.effective_tax_rate": Decimal("0.2"),
        "fundamental.research.financial_debt": Decimal("250"),
        "fundamental.research.financial_debt_to_assets": Decimal("0.125"),
        "fundamental.research.financial_debt_to_equity": Decimal("0.3125"),
        "fundamental.research.financial_debt_to_free_cash_flow": Decimal("1.25"),
        "fundamental.research.fixed_asset_turnover": Decimal("2.5"),
        "fundamental.research.free_cash_flow": Decimal("200"),
        "fundamental.research.free_cash_flow_margin": Decimal("0.2"),
        "fundamental.research.free_cash_flow_per_diluted_share": Decimal("2"),
        "fundamental.research.free_cash_flow_to_net_income": Decimal("1"),
        "fundamental.research.gross_margin": Decimal("0.4"),
        "fundamental.research.interest_coverage": Decimal("10"),
        "fundamental.research.lease_liabilities": Decimal("70"),
        "fundamental.research.net_debt": Decimal("-100"),
        "fundamental.research.net_debt_to_free_cash_flow": Decimal("-0.5"),
        "fundamental.research.net_liquid_assets": Decimal("150"),
        "fundamental.research.net_margin": Decimal("0.2"),
        "fundamental.research.operating_cash_flow_margin": Decimal("0.3"),
        "fundamental.research.operating_cash_flow_to_net_income": Decimal("1.5"),
        "fundamental.research.operating_margin": Decimal("0.25"),
        "fundamental.research.research_and_development_to_revenue": Decimal("0.08"),
        "fundamental.research.return_on_assets_ending_balance": Decimal("0.1"),
        "fundamental.research.return_on_equity_ending_balance": Decimal("0.25"),
        "fundamental.research.return_on_invested_capital_ending_balance": Decimal(
            "0.2857142857142857142857142857142857"
        ),
        "fundamental.research.revenue_per_diluted_share": Decimal("10"),
        "fundamental.research.selling_general_and_administrative_to_revenue": Decimal("0.06"),
        "fundamental.research.share_based_compensation_to_revenue": Decimal("0.02"),
        "fundamental.research.shareholder_distributions": Decimal("150"),
        "fundamental.research.shareholder_distributions_to_free_cash_flow": Decimal("0.75"),
        "fundamental.research.shares_outstanding": Decimal("95"),
        "fundamental.research.total_financial_obligations": Decimal("320"),
        "fundamental.research.working_capital": Decimal("250"),
    }
    assert result.coverage.metrics_returned == 40
    assert result.coverage.observations_selected == len(_VALUES)
    assert result.traceability_verified
    assert storage.observations.calls == 1
    assert all(
        metric.available_at == max(item.available_at for item in metric.inputs)
        for metric in result.periods[0].metrics
    )
    assert all(
        item.observation_id in {observation.observation_id for observation in observations}
        for metric in result.periods[0].metrics
        for item in metric.inputs
    )


def test_configured_issuer_isolated_through_research_history_and_analysis() -> None:
    amd = SecAssetConfiguration(
        asset_id="equity:us:amd",
        cik="0000002488",
        ticker="AMD",
        submissions_source_id="sec-edgar:amd:submissions",
        companyfacts_source_id="sec-edgar:amd:companyfacts",
        name="Advanced Micro Devices, Inc.",
        asset_class=AssetClass.EQUITY,
        quote_currency="USD",
        exchange="NASDAQ",
    )
    apple_observations = [_observation(field_name, value) for field_name, value in _VALUES.items()]
    amd_observations = [
        _observation(
            field_name,
            value,
            asset_id=amd.asset_id,
            source_id=amd.companyfacts_source_id,
            transformation_version=GENERIC_TRANSFORMATION_VERSION,
        )
        for field_name, value in _VALUES.items()
    ]
    wrong_source = _observation(
        "fundamental.revenue",
        "999999",
        asset_id=amd.asset_id,
        source_id=COMPANYFACTS_SOURCE_ID,
        transformation_version=GENERIC_TRANSFORMATION_VERSION,
    )
    storage = _Storage([*apple_observations, *amd_observations, wrong_source])
    research_service = SecIssuerFundamentalResearchService(
        storage,  # type: ignore[arg-type]
        amd,
    )

    research = research_service.query(_request())
    history = SecIssuerFundamentalResearchHistoryService(research_service).query(_request())
    analysis = SecIssuerFundamentalAnalysisService(
        SecIssuerFundamentalResearchHistoryService(research_service)
    ).query(_request())
    apple = AaplFundamentalResearchService(storage).query(  # type: ignore[arg-type]
        _request()
    )

    assert research_service.configuration == amd
    assert research.schema_version == "sec-fundamental-research-v3"
    assert research.asset_id == amd.asset_id
    assert research.source_id == amd.companyfacts_source_id
    assert research.coverage.observations_examined == len(amd_observations)
    assert research.coverage.observations_eligible == len(amd_observations)
    assert research.coverage.metrics_returned == 40
    amd_ids = {item.observation_id for item in amd_observations}
    assert {
        item.observation_id for metric in research.periods[0].metrics for item in metric.inputs
    } <= amd_ids
    generic_interest = next(
        item
        for item in research.definitions
        if item.metric_key == "fundamental.research.interest_coverage"
    )
    assert "Apple" not in " ".join(generic_interest.limitations)
    assert history.schema_version == "sec-fundamental-research-history-v3"
    assert history.asset_id == amd.asset_id
    assert history.research == research
    assert analysis.schema_version == "sec-fundamental-analysis-v2"
    assert analysis.asset_id == amd.asset_id
    assert analysis.source_id == amd.companyfacts_source_id
    assert analysis.coverage.latest_period_metrics == 40
    assert apple.schema_version == "aapl-fundamental-research-v2"
    apple_interest = next(
        item
        for item in apple.definitions
        if item.metric_key == "fundamental.research.interest_coverage"
    )
    assert "Apple" in " ".join(apple_interest.limitations)

    tampered = research.to_json_dict()
    generic_interest_metric = next(
        item
        for item in tampered["periods"][0]["metrics"]  # type: ignore[index]
        if item["metric_key"] == "fundamental.research.interest_coverage"
    )
    generic_interest_metric["limitations"] = list(apple_interest.limitations)
    with pytest.raises(ValidationError, match="issuer contract"):
        AaplFundamentalResearchResult.model_validate(tampered)


def test_revision_selection_is_point_in_time_and_range_is_inclusive() -> None:
    prior_period = date(2024, 9, 28)
    amendment_at = _AVAILABLE_AT + timedelta(days=10)
    observations = [
        _observation("fundamental.current_assets", "400", period_end=prior_period),
        _observation("fundamental.current_liabilities", "200", period_end=prior_period),
        _observation("fundamental.current_assets", "500"),
        _observation("fundamental.current_assets", "600", available_at=amendment_at),
        _observation("fundamental.current_liabilities", "250"),
    ]
    service = AaplFundamentalResearchService(_Storage(observations))  # type: ignore[arg-type]

    before = service.query(
        _request(
            known_at=amendment_at - timedelta(seconds=1),
            start=_PERIOD_END,
            end=_PERIOD_END,
        )
    )
    after = service.query(_request(known_at=amendment_at, limit=1))

    assert _metric_values(before)["fundamental.research.current_ratio"] == Decimal("2")
    assert _metric_values(after)["fundamental.research.current_ratio"] == Decimal("2.4")
    assert before.coverage.observations_superseded == 0
    assert after.coverage.observations_superseded == 1
    assert [period.period_end.date() for period in after.periods] == [_PERIOD_END]


def test_equally_available_conflicting_revisions_fail() -> None:
    observations = [
        _observation("fundamental.current_assets", "500"),
        _observation("fundamental.current_assets", "501"),
        _observation("fundamental.current_liabilities", "250"),
    ]

    with pytest.raises(AmbiguousFundamentalResearchRevisionError):
        AaplFundamentalResearchService(_Storage(observations)).query(  # type: ignore[arg-type]
            _request()
        )


def test_non_positive_denominators_are_visible_and_safe() -> None:
    observations = [
        _observation("fundamental.cash_and_cash_equivalents", "100"),
        _observation("fundamental.current_assets", "500"),
        _observation("fundamental.current_liabilities", "0"),
    ]

    result = AaplFundamentalResearchService(_Storage(observations)).query(  # type: ignore[arg-type]
        _request()
    )

    assert _metric_values(result) == {"fundamental.research.working_capital": Decimal("500")}
    assert (
        result.coverage.skipped_counts["fundamental.research.cash_ratio:non_positive_denominator"]
        == 1
    )
    assert (
        result.coverage.skipped_counts[
            "fundamental.research.current_ratio:non_positive_denominator"
        ]
        == 1
    )


def test_invalid_tax_rate_skips_effective_rate_and_roic_without_hiding_other_returns() -> None:
    observations = [
        _observation("fundamental.assets", "2000"),
        _observation("fundamental.net_income", "200"),
        _observation("fundamental.income_before_tax", "100"),
        _observation("fundamental.income_tax_expense", "120"),
        _observation("fundamental.operating_income", "250"),
        _observation("fundamental.stockholders_equity", "800"),
        _observation("fundamental.commercial_paper", "50"),
        _observation("fundamental.long_term_debt_current", "20"),
        _observation("fundamental.long_term_debt_noncurrent", "180"),
        _observation("fundamental.cash_and_cash_equivalents", "200"),
        _observation("fundamental.marketable_securities_current", "100"),
        _observation("fundamental.marketable_securities_noncurrent", "50"),
    ]

    result = AaplFundamentalResearchService(_Storage(observations)).query(  # type: ignore[arg-type]
        _request()
    )

    values = _metric_values(result)
    assert values["fundamental.research.return_on_assets_ending_balance"] == Decimal("0.1")
    assert "fundamental.research.effective_tax_rate" not in values
    assert "fundamental.research.return_on_invested_capital_ending_balance" not in values
    assert (
        result.coverage.skipped_counts[
            "fundamental.research.effective_tax_rate:tax_rate_out_of_range"
        ]
        == 1
    )


def test_non_positive_net_income_skips_conversion_but_preserves_other_metrics() -> None:
    observations = [
        _observation("fundamental.revenue", "1000"),
        _observation("fundamental.net_income", "0"),
        _observation("fundamental.operating_cash_flow", "300"),
        _observation("fundamental.capital_expenditures", "100"),
    ]

    result = AaplFundamentalResearchService(_Storage(observations)).query(  # type: ignore[arg-type]
        _request()
    )

    assert _metric_values(result) == {
        "fundamental.research.capex_to_operating_cash_flow": Decimal(
            "0.3333333333333333333333333333333333"
        ),
        "fundamental.research.free_cash_flow": Decimal("200"),
        "fundamental.research.free_cash_flow_margin": Decimal("0.2"),
        "fundamental.research.net_margin": Decimal("0"),
        "fundamental.research.operating_cash_flow_margin": Decimal("0.3"),
    }
    assert (
        result.coverage.skipped_counts[
            "fundamental.research.free_cash_flow_to_net_income:non_positive_denominator"
        ]
        == 1
    )
    assert (
        result.coverage.skipped_counts[
            "fundamental.research.operating_cash_flow_to_net_income:non_positive_denominator"
        ]
        == 1
    )


def test_zero_diluted_shares_skip_per_share_calculations_without_infinity() -> None:
    observations = [
        _observation("fundamental.revenue", "1000"),
        _observation("fundamental.operating_cash_flow", "300"),
        _observation("fundamental.capital_expenditures", "100"),
        _observation("fundamental.weighted_average_diluted_shares", "0"),
    ]

    result = AaplFundamentalResearchService(_Storage(observations)).query(  # type: ignore[arg-type]
        _request()
    )

    assert "fundamental.research.revenue_per_diluted_share" not in _metric_values(result)
    assert "fundamental.research.free_cash_flow_per_diluted_share" not in _metric_values(result)
    assert (
        result.coverage.skipped_counts[
            "fundamental.research.revenue_per_diluted_share:non_positive_denominator"
        ]
        == 1
    )


def test_malformed_evidence_is_rejected_before_calculation() -> None:
    observation = _observation(
        "fundamental.current_assets",
        "500",
        record_key_updates={"tag": "WrongTag"},
    )

    with pytest.raises(MalformedFundamentalResearchObservationError, match="tag"):
        AaplFundamentalResearchService(_Storage([observation])).query(  # type: ignore[arg-type]
            _request()
        )

    wrong_unit = _observation(
        "fundamental.diluted_earnings_per_share",
        "2.01",
        unit="USD",
    )
    with pytest.raises(MalformedFundamentalResearchObservationError, match="unit"):
        AaplFundamentalResearchService(_Storage([wrong_unit])).query(  # type: ignore[arg-type]
            _request()
        )


def test_scoped_repository_read_preserves_pit_coverage_and_revisions() -> None:
    decoy_period = date(2024, 9, 28)
    amendment_at = _AVAILABLE_AT + timedelta(days=10)
    observations = [
        _observation("fundamental.current_assets", "400", period_end=decoy_period),
        _observation("fundamental.current_liabilities", "200", period_end=decoy_period),
        _observation("fundamental.current_assets", "500"),
        _observation("fundamental.current_assets", "600", available_at=amendment_at),
        _observation("fundamental.current_liabilities", "250"),
    ]
    decoys = [
        _observation(
            "fundamental.revenue",
            "999999",
            asset_id="equity:us:amd",
            source_id="sec-edgar:amd:companyfacts",
        ),
        _observation(
            "fundamental.revenue",
            "999999",
            frequency=DataFrequency.QUARTERLY,
        ),
        _observation(
            "fundamental.revenue",
            "999999",
            available_at=_KNOWN_AT + timedelta(days=30),
        ),
        _observation(
            "fundamental.revenue",
            "1",
            frequency=DataFrequency.QUARTERLY,
            available_at=amendment_at - timedelta(seconds=1),
        ),
    ]
    storage = _Storage([*observations, *decoys])

    service = AaplFundamentalResearchService(storage)  # type: ignore[arg-type]
    before = service.query(
        _request(
            known_at=amendment_at - timedelta(seconds=1),
            start=_PERIOD_END,
            end=_PERIOD_END,
        )
    )
    after = service.query(_request(known_at=amendment_at, limit=1))

    assert _metric_values(before)["fundamental.research.current_ratio"] == Decimal("2")
    assert _metric_values(after)["fundamental.research.current_ratio"] == Decimal("2.4")
    assert before.coverage.observations_superseded == 0
    assert after.coverage.observations_superseded == 1
    assert before.coverage.observations_examined == len(observations) - 1
    assert after.coverage.observations_examined == len(observations)
    assert after.coverage.observations_eligible == len(observations)
    assert before.coverage.observations_eligible == 2
    assert storage.observations.hydrated == sum(
        [before.coverage.observations_examined, after.coverage.observations_examined]
    )
    assert [period.period_end.date() for period in after.periods] == [_PERIOD_END]


def test_scoped_research_rejects_malformed_eligible_evidence() -> None:
    observation = _observation(
        "fundamental.current_assets",
        "500",
        record_key_updates={"tag": "WrongTag"},
    )

    with pytest.raises(MalformedFundamentalResearchObservationError, match="tag"):
        AaplFundamentalResearchService(_Storage([observation])).query(  # type: ignore[arg-type]
            _request()
        )


def test_dei_annual_shares_are_selected_with_exact_origin() -> None:
    dei = _observation(
        "fundamental.shares_outstanding",
        "253715190",
        taxonomy=DEI_TAXONOMY,
        transformation_version=DEI_SHARES_TRANSFORMATION_VERSION,
    )
    observations = [
        _observation(field_name, value)
        for field_name, value in _VALUES.items()
        if field_name != "fundamental.shares_outstanding"
    ]
    observations.append(dei)

    result = AaplFundamentalResearchService(_Storage(observations)).query(  # type: ignore[arg-type]
        _request()
    )

    assert _metric_values(result)["fundamental.research.shares_outstanding"] == Decimal("253715190")
    metric = next(
        item
        for item in result.periods[0].metrics
        if item.metric_key == "fundamental.research.shares_outstanding"
    )
    assert metric.inputs[0].observation_id == dei.observation_id
    assert metric.inputs[0].field_name == "fundamental.shares_outstanding"
    assert result.coverage.observations_eligible == len(observations)


def test_dei_version_is_rejected_outside_its_declared_contract() -> None:
    with pytest.raises(MalformedFundamentalResearchObservationError, match="DEI research"):
        AaplFundamentalResearchService(
            _Storage(
                [
                    _observation(
                        "fundamental.revenue",
                        "1000",
                        transformation_version=DEI_SHARES_TRANSFORMATION_VERSION,
                    )
                ]
            )  # type: ignore[arg-type]
        ).query(_request())

    with pytest.raises(MalformedFundamentalResearchObservationError, match="tag"):
        AaplFundamentalResearchService(
            _Storage(
                [
                    _observation(
                        "fundamental.shares_outstanding",
                        "100",
                        taxonomy=DEI_TAXONOMY,
                        tag="CommonStockSharesOutstanding",
                        transformation_version=DEI_SHARES_TRANSFORMATION_VERSION,
                    )
                ]
            )  # type: ignore[arg-type]
        ).query(_request())

    with pytest.raises(MalformedFundamentalResearchObservationError, match="transformation"):
        AaplFundamentalResearchService(
            _Storage(
                [
                    _observation(
                        "fundamental.shares_outstanding",
                        "100",
                        taxonomy=DEI_TAXONOMY,
                    )
                ]
            )  # type: ignore[arg-type]
        ).query(_request())

    with pytest.raises(MalformedFundamentalResearchObservationError, match="unit"):
        AaplFundamentalResearchService(
            _Storage(
                [
                    _observation(
                        "fundamental.shares_outstanding",
                        "100",
                        taxonomy=DEI_TAXONOMY,
                        unit="USD",
                        transformation_version=DEI_SHARES_TRANSFORMATION_VERSION,
                    )
                ]
            )  # type: ignore[arg-type]
        ).query(_request())


def test_dei_non_positive_value_is_rejected() -> None:
    observation = _observation(
        "fundamental.shares_outstanding",
        "0",
        taxonomy=DEI_TAXONOMY,
        transformation_version=DEI_SHARES_TRANSFORMATION_VERSION,
    )

    with pytest.raises(MalformedFundamentalResearchObservationError, match="positive"):
        AaplFundamentalResearchService(_Storage([observation])).query(  # type: ignore[arg-type]
            _request()
        )


def test_dei_shares_read_scope_is_bounded_and_point_in_time() -> None:
    dei = _observation(
        "fundamental.shares_outstanding",
        "100",
        taxonomy=DEI_TAXONOMY,
        transformation_version=DEI_SHARES_TRANSFORMATION_VERSION,
    )
    revenue = _observation("fundamental.revenue", "1000")
    baseline = AaplFundamentalResearchService(_Storage([dei, revenue])).query(  # type: ignore[arg-type]
        _request()
    )
    decoys = [
        _observation(
            "fundamental.revenue",
            "999999",
            asset_id="equity:us:amd",
            source_id="sec-edgar:amd:companyfacts",
            transformation_version=GENERIC_TRANSFORMATION_VERSION,
        )
        for _ in range(5)
    ]
    decoys.extend(
        _observation("fundamental.revenue", "999999", frequency=DataFrequency.QUARTERLY)
        for _ in range(3)
    )
    decoys.extend(
        _observation(
            "fundamental.revenue",
            "999999",
            available_at=_KNOWN_AT + timedelta(days=30),
        )
        for _ in range(2)
    )
    storage = _Storage([dei, revenue, *decoys])

    result = AaplFundamentalResearchService(storage).query(_request())  # type: ignore[arg-type]

    assert result.model_dump_json() == baseline.model_dump_json()
    assert storage.observations.hydrated == 2


def test_us_gaap_revenue_alias_is_admitted_in_research_service_and_evidence() -> None:
    observations = [
        _observation(
            "fundamental.revenue",
            "1000",
            tag="Revenues",
            transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
        ),
        _observation("fundamental.net_income", "200"),
        _observation("fundamental.assets", "2000"),
        _observation("fundamental.stockholders_equity", "800"),
        _observation("fundamental.gross_profit", "400"),
        _observation("fundamental.operating_income", "250"),
    ]
    storage = _Storage(observations)
    service = AaplFundamentalResearchService(storage)  # type: ignore[arg-type]

    result = service.query(_request())
    evidence = service.select_annual_evidence(
        known_at=_KNOWN_AT,
        start_period_end=_PERIOD_END,
        end_period_end=_PERIOD_END,
        field_names=frozenset({"fundamental.revenue"}),
    )

    margins = {
        metric.metric_key: metric.value
        for metric in result.periods[0].metrics
        if metric.metric_key
        in {
            "fundamental.research.gross_margin",
            "fundamental.research.operating_margin",
        }
    }
    assert margins["fundamental.research.gross_margin"] == Decimal("0.4")
    assert margins["fundamental.research.operating_margin"] == Decimal("0.25")
    assert ("fundamental.revenue", _PERIOD_END) in evidence.selected
    selected_rev = evidence.selected[("fundamental.revenue", _PERIOD_END)]
    assert json.loads(selected_rev.source.record_key or "{}")["tag"] == "Revenues"

    bad_observations = [
        _observation(
            "fundamental.net_income",
            "200",
            tag="Revenues",
            transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
        ),
        _observation(
            "fundamental.revenue",
            "1000",
            transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
        ),
        _observation(
            "fundamental.revenue",
            "1000",
            tag="Revenues",
            transformation_version=TRANSFORMATION_VERSION,
        ),
        _observation(
            "fundamental.revenue",
            "1000",
            tag="OtherRevenueTag",
            transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
        ),
    ]
    for bad in bad_observations:
        with pytest.raises(MalformedFundamentalResearchObservationError):
            AaplFundamentalResearchService(_Storage([bad])).query(_request())  # type: ignore[arg-type]

    ifrs_config = SecAssetConfiguration(
        asset_id="equity:us:tsm",
        cik="0001046179",
        ticker="TSM",
        submissions_source_id="sec-edgar:tsm:submissions",
        companyfacts_source_id="sec-edgar:tsm:companyfacts",
        name="Taiwan Semiconductor",
        asset_class=AssetClass.EQUITY,
        quote_currency="USD",
        exchange="NYSE",
        accounting_standard=SecAccountingStandard.IFRS,
    )
    bad_ifrs = _observation(
        "fundamental.revenue",
        "1000",
        asset_id=ifrs_config.asset_id,
        source_id=ifrs_config.companyfacts_source_id,
        taxonomy="ifrs-full",
        tag="Revenues",
        transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
    )
    with pytest.raises(MalformedFundamentalResearchObservationError, match="non-US-GAAP"):
        SecIssuerFundamentalResearchService(
            _Storage([bad_ifrs]),  # type: ignore[arg-type]
            configuration=ifrs_config,
        ).query(
            AaplFundamentalResearchRequest(
                known_at=_KNOWN_AT,
                frequency=DataFrequency.ANNUAL,
            )
        )
