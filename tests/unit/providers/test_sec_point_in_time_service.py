"""Tests for read-only SEC point-in-time revision selection."""

import json
from collections.abc import Collection
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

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
    REVENUE_ALIAS_TRANSFORMATION_VERSION,
    TRANSFORMATION_VERSION,
)
from investment_analyst.providers.fundamentals.sec_point_in_time_service import (
    AmbiguousSecFundamentalRevisionError,
    MalformedSecFundamentalObservationError,
    SecAaplFundamentalPointInTimeService,
    SecFundamentalQueryError,
    SecIssuerFundamentalPointInTimeService,
)
from investment_analyst.providers.fundamentals.sec_query_models import (
    SecFundamentalAmbiguityPolicy,
    SecFundamentalQuery,
)


class _ObservationRepository:
    def __init__(self, observations: list[NormalizedObservation]) -> None:
        self._observations = observations
        self.calls = 0
        self.last_kwargs: dict[str, object] = {}

    def list(
        self,
        *,
        asset_id: str | None = None,
        field_name: str | None = None,
        field_names: Collection[str] | None = None,
        frequency: DataFrequency | None = None,
        quality: DataQuality | None = None,
        observed_from: datetime | None = None,
        observed_before: datetime | None = None,
        available_from: datetime | None = None,
        available_to: datetime | None = None,
        period_end_from: datetime | date | None = None,
        period_end_to: datetime | date | None = None,
    ) -> list[NormalizedObservation]:
        self.calls += 1
        self.last_kwargs = {
            "asset_id": asset_id,
            "field_name": field_name,
            "field_names": field_names,
            "frequency": frequency,
            "quality": quality,
            "observed_from": observed_from,
            "observed_before": observed_before,
            "available_from": available_from,
            "available_to": available_to,
            "period_end_from": period_end_from,
            "period_end_to": period_end_to,
        }
        res = self._observations
        if asset_id is not None:
            res = [item for item in res if item.asset_id == asset_id]
        if field_name is not None:
            res = [item for item in res if item.field_name == field_name]
        if field_names is not None:
            field_set = set(field_names)
            res = [item for item in res if item.field_name in field_set]
        if frequency is not None:
            res = [item for item in res if item.frequency is frequency]
        if quality is not None:
            res = [item for item in res if item.quality is quality]
        if available_from is not None:
            res = [item for item in res if item.available_at >= available_from]
        if available_to is not None:
            res = [item for item in res if item.available_at <= available_to]
        if period_end_from is not None:
            p_from = (
                period_end_from
                if isinstance(period_end_from, date) and not isinstance(period_end_from, datetime)
                else period_end_from.date()
            )
            res = [
                item
                for item in res
                if item.period_end is not None and item.period_end.date() >= p_from
            ]
        if period_end_to is not None:
            p_to = (
                period_end_to
                if isinstance(period_end_to, date) and not isinstance(period_end_to, datetime)
                else period_end_to.date()
            )
            res = [
                item
                for item in res
                if item.period_end is not None and item.period_end.date() <= p_to
            ]
        return res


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
    *,
    field_name: str = "fundamental.revenue",
    value: str = "100",
    period_end: date = date(2025, 9, 27),
    available_at: datetime = datetime(2025, 10, 31, 20, tzinfo=UTC),
    normalized_at: datetime = datetime(2025, 11, 1, tzinfo=UTC),
    accession: str = "0000320193-25-000001",
    frequency: DataFrequency = DataFrequency.ANNUAL,
    source_id: str = COMPANYFACTS_SOURCE_ID,
    transformation_version: str = TRANSFORMATION_VERSION,
    quality: DataQuality = DataQuality.VALID,
    raw_record_id: UUID | None = None,
    record_key_updates: dict[str, object] | None = None,
    asset_id: str = ASSET_ID,
) -> NormalizedObservation:
    raw_id = raw_record_id or uuid4()
    instant = field_name in {
        "fundamental.assets",
        "fundamental.liabilities",
        "fundamental.stockholders_equity",
    }
    duration_days = 89 if frequency is DataFrequency.QUARTERLY else 363
    period_start = (
        None
        if instant
        else datetime.combine(
            period_end - timedelta(days=duration_days),
            datetime.min.time(),
            tzinfo=UTC,
        )
    )
    effective_normalized_at = max(normalized_at, available_at)
    key: dict[str, object] = {
        "accession_number": accession,
        "taxonomy": "us-gaap",
        "tag": {
            "fundamental.revenue": "RevenueFromContractWithCustomerExcludingAssessedTax",
            "fundamental.net_income": "NetIncomeLoss",
            "fundamental.assets": "Assets",
            "fundamental.liabilities": "Liabilities",
            "fundamental.stockholders_equity": "StockholdersEquity",
        }.get(field_name, "Unknown"),
        "unit": "USD",
        "period": period_end.isoformat(),
        "companyfacts_record_id": str(raw_id),
        "submissions_record_id": str(uuid4()),
        "form": "10-K" if frequency is DataFrequency.ANNUAL else "10-Q",
        "fiscal_year": "2025",
        "fiscal_period": "FY" if frequency is DataFrequency.ANNUAL else "Q3",
    }
    if record_key_updates:
        key.update(record_key_updates)
    return NormalizedObservation(
        observation_id=uuid4(),
        raw_record_id=raw_id,
        asset_id=asset_id,
        field_name=field_name,
        value=Decimal(value),
        unit="USD",
        frequency=frequency,
        observed_at=datetime.combine(period_end, datetime.min.time(), tzinfo=UTC),
        period_start=period_start,
        period_end=datetime.combine(period_end, datetime.min.time(), tzinfo=UTC),
        available_at=available_at,
        normalized_at=effective_normalized_at,
        source=SourceReference(
            source_id=source_id,
            record_key=json.dumps(key, separators=(",", ":"), sort_keys=True),
            retrieved_at=datetime(2025, 11, 1, tzinfo=UTC),
        ),
        quality=quality,
        transformation_version=transformation_version,
    )


def _query(
    known_at: datetime,
    *,
    frequency: DataFrequency = DataFrequency.ANNUAL,
    start: date | None = None,
    end: date | None = None,
    limit: int | None = None,
    asset_id: str = ASSET_ID,
    ambiguity_policy: SecFundamentalAmbiguityPolicy = SecFundamentalAmbiguityPolicy.RAISE,
) -> SecFundamentalQuery:
    return SecFundamentalQuery(
        asset_id=asset_id,
        known_at=known_at,
        frequency=frequency,
        start_period_end=start,
        end_period_end=end,
        limit=limit,
        ambiguity_policy=ambiguity_policy,
    )


def test_query_is_inclusive_and_selects_amendment_point_in_time() -> None:
    original = _observation(value="100")
    amendment_time = original.available_at + timedelta(days=10)
    amendment = _observation(
        value="105",
        available_at=amendment_time,
        accession="0000320193-25-000002",
    )
    storage = _Storage([original, amendment])
    service = SecAaplFundamentalPointInTimeService(storage)  # type: ignore[arg-type]

    before = service.query(_query(amendment_time - timedelta(seconds=1)))
    at = service.query(_query(amendment_time))
    after = service.query(_query(amendment_time + timedelta(days=1)))

    assert before.periods[0].facts[0].value == Decimal("100")
    assert at.periods[0].facts[0].value == Decimal("105")
    assert after.periods[0].facts[0].value == Decimal("105")
    assert at.periods[0].facts[0].superseded_count == 1
    assert storage.observations.calls == 3


def test_normalized_after_known_at_does_not_exclude_public_fact() -> None:
    observation = _observation(
        normalized_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    storage = _Storage([observation])

    result = SecAaplFundamentalPointInTimeService(storage).query(  # type: ignore[arg-type]
        _query(observation.available_at)
    )

    assert result.observations_selected == 1


def test_frequency_range_partial_period_and_limit() -> None:
    observations = [
        _observation(period_end=date(2024, 9, 28), value="80"),
        _observation(period_end=date(2025, 9, 27), value="100"),
        _observation(
            field_name="fundamental.assets",
            period_end=date(2025, 9, 27),
            value="200",
        ),
        _observation(
            period_end=date(2025, 6, 28),
            value="25",
            frequency=DataFrequency.QUARTERLY,
        ),
    ]
    storage = _Storage(observations)
    service = SecAaplFundamentalPointInTimeService(storage)  # type: ignore[arg-type]

    annual = service.query(
        _query(
            datetime(2026, 1, 1, tzinfo=UTC),
            start=date(2025, 1, 1),
            limit=1,
        )
    )
    quarterly = service.query(
        _query(datetime(2026, 1, 1, tzinfo=UTC), frequency=DataFrequency.QUARTERLY)
    )

    assert [period.period_end.date() for period in annual.periods] == [date(2025, 9, 27)]
    assert annual.periods[0].available_fields == (
        "fundamental.assets",
        "fundamental.revenue",
    )
    assert not annual.periods[0].is_complete
    assert quarterly.periods[0].facts[0].frequency is DataFrequency.QUARTERLY


def test_market_foreign_quality_and_transformation_observations_are_ignored() -> None:
    valid = _observation()
    wrong_source = _observation(source_id="simulated:daily-bars")
    wrong_quality = _observation(quality=DataQuality.PARTIAL)
    wrong_version = _observation(transformation_version="other-version")
    market = _observation(field_name="close", source_id="simulated:daily-bars")
    storage = _Storage([valid, wrong_source, wrong_quality, wrong_version, market])

    result = SecAaplFundamentalPointInTimeService(storage).query(  # type: ignore[arg-type]
        _query(datetime(2026, 1, 1, tzinfo=UTC))
    )

    assert result.observations_examined == 3
    assert result.observations_eligible == 1
    assert result.observations_selected == 1


def test_query_pushes_down_sql_filters() -> None:
    storage = _Storage([_observation()])
    service = SecAaplFundamentalPointInTimeService(storage)  # type: ignore[arg-type]
    start = date(2025, 1, 1)
    end = date(2025, 12, 31)
    query_req = _query(
        datetime(2026, 1, 1, tzinfo=UTC),
        start=start,
        end=end,
        frequency=DataFrequency.ANNUAL,
    )
    service.query(query_req)

    assert storage.observations.last_kwargs["asset_id"] == ASSET_ID
    assert storage.observations.last_kwargs["quality"] is DataQuality.VALID
    assert storage.observations.last_kwargs["frequency"] is DataFrequency.ANNUAL
    assert storage.observations.last_kwargs["available_to"] == datetime(2026, 1, 1, tzinfo=UTC)
    assert storage.observations.last_kwargs["period_end_from"] == start
    assert storage.observations.last_kwargs["period_end_to"] == end
    assert "fundamental.revenue" in storage.observations.last_kwargs["field_names"]


def test_identical_duplicate_collapses_and_conflicting_tie_fails() -> None:
    original = _observation()
    identical = original.model_copy()
    storage = _Storage([original, identical])
    service = SecAaplFundamentalPointInTimeService(storage)  # type: ignore[arg-type]

    result = service.query(_query(datetime(2026, 1, 1, tzinfo=UTC)))
    assert result.observations_selected == 1

    conflict = _observation(value="101", available_at=original.available_at)
    conflict_storage = _Storage([original, conflict])
    with pytest.raises(AmbiguousSecFundamentalRevisionError):
        SecAaplFundamentalPointInTimeService(conflict_storage).query(  # type: ignore[arg-type]
            _query(datetime(2026, 1, 1, tzinfo=UTC))
        )


def test_malformed_record_keys_and_contradictions_are_rejected() -> None:
    malformed = _observation().model_copy(
        update={
            "source": SourceReference(
                source_id=COMPANYFACTS_SOURCE_ID,
                record_key="not-json",
                retrieved_at=datetime(2025, 11, 1, tzinfo=UTC),
            )
        }
    )
    storage = _Storage([malformed])
    with pytest.raises(MalformedSecFundamentalObservationError):
        SecAaplFundamentalPointInTimeService(storage).query(  # type: ignore[arg-type]
            _query(datetime(2026, 1, 1, tzinfo=UTC))
        )

    contradiction = _observation(record_key_updates={"period": "2024-01-01"})
    with pytest.raises(MalformedSecFundamentalObservationError):
        SecAaplFundamentalPointInTimeService(_Storage([contradiction])).query(  # type: ignore[arg-type]
            _query(datetime(2026, 1, 1, tzinfo=UTC))
        )


def test_service_reads_observations_once_and_never_accesses_raw_records() -> None:
    storage = _Storage([_observation()])

    result = SecAaplFundamentalPointInTimeService(storage).query(  # type: ignore[arg-type]
        _query(datetime(2026, 1, 1, tzinfo=UTC))
    )

    assert result.traceability_verified
    assert storage.observations.calls == 1


def test_configured_issuer_is_isolated_by_asset_source_and_transformation() -> None:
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
    apple = _observation()
    amd_valid = _observation(
        asset_id=amd.asset_id,
        source_id=amd.companyfacts_source_id,
        transformation_version=GENERIC_TRANSFORMATION_VERSION,
        accession="0000002488-25-000001",
        value="200",
    )
    amd_wrong_source = _observation(
        asset_id=amd.asset_id,
        source_id=COMPANYFACTS_SOURCE_ID,
        transformation_version=GENERIC_TRANSFORMATION_VERSION,
        accession="0000002488-25-000002",
        value="300",
    )
    storage = _Storage([apple, amd_valid, amd_wrong_source])
    service = SecIssuerFundamentalPointInTimeService(  # type: ignore[arg-type]
        storage,
        amd,
    )

    result = service.query(_query(datetime(2026, 1, 1, tzinfo=UTC), asset_id=amd.asset_id))

    assert result.observations_examined == 2
    assert result.observations_eligible == 1
    assert result.periods[0].facts[0].value == Decimal("200")
    assert result.periods[0].facts[0].source_id == amd.companyfacts_source_id

    with pytest.raises(SecFundamentalQueryError, match="does not match"):
        service.query(_query(datetime(2026, 1, 1, tzinfo=UTC)))


def test_report_mode_returns_conflict_without_selecting_or_fallback() -> None:
    period_end = date(2025, 9, 27)
    available = datetime(2025, 10, 31, 20, tzinfo=UTC)
    revenue_a = _observation(
        value="100",
        period_end=period_end,
        available_at=available,
        accession="0000320193-25-000001",
    )
    revenue_b = _observation(
        value="101",
        period_end=period_end,
        available_at=available,
        accession="0000320193-25-000002",
    )
    assets = _observation(
        field_name="fundamental.assets",
        value="200",
        period_end=period_end,
        available_at=available,
    )
    service = SecAaplFundamentalPointInTimeService(_Storage([revenue_a, revenue_b, assets]))  # type: ignore[arg-type]

    result = service.query(
        _query(
            datetime(2026, 1, 1, tzinfo=UTC),
            ambiguity_policy=SecFundamentalAmbiguityPolicy.REPORT,
        )
    )

    assert result.has_conflicts is True
    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    assert conflict.field_name == "fundamental.revenue"
    assert conflict.reason == "equal_available_at_semantic_conflict"
    assert conflict.tied_available_at == (available,)
    assert {candidate.value for candidate in conflict.candidates} == {
        Decimal("100"),
        Decimal("101"),
    }
    assert all(candidate.superseded_count == 0 for candidate in conflict.candidates)
    period = result.periods[0]
    assert period.conflict_fields == ("fundamental.revenue",)
    assert period.available_fields == ("fundamental.assets",)
    assert [fact.field_name for fact in period.facts] == ["fundamental.assets"]
    assert "fundamental.revenue" in period.missing_fields
    assert period.is_complete is False
    assert result.observations_eligible == 3
    assert result.observations_selected == 1
    assert result.observations_superseded == 0

    payload = result.to_json_dict()
    assert payload["query"]["ambiguity_policy"] == "report"
    assert payload["has_conflicts"] is True
    assert payload["conflicts"][0]["field_name"] == "fundamental.revenue"
    assert payload["periods"][0]["conflict_fields"] == ["fundamental.revenue"]


def test_report_mode_conflict_only_period_remains_explicit_and_empty() -> None:
    period_end = date(2025, 9, 27)
    available = datetime(2025, 10, 31, 20, tzinfo=UTC)
    revenue_a = _observation(
        value="100",
        period_end=period_end,
        available_at=available,
        accession="0000320193-25-000001",
    )
    revenue_b = _observation(
        value="101",
        period_end=period_end,
        available_at=available,
        accession="0000320193-25-000002",
    )
    result = SecAaplFundamentalPointInTimeService(  # type: ignore[arg-type]
        _Storage([revenue_a, revenue_b])
    ).query(
        _query(
            datetime(2026, 1, 1, tzinfo=UTC),
            ambiguity_policy=SecFundamentalAmbiguityPolicy.REPORT,
        )
    )

    assert result.periods_returned == 1
    period = result.periods[0]
    assert period.facts == ()
    assert period.available_fields == ()
    assert period.conflict_fields == ("fundamental.revenue",)
    assert period.missing_fields == (
        "fundamental.assets",
        "fundamental.liabilities",
        "fundamental.net_income",
        "fundamental.revenue",
        "fundamental.stockholders_equity",
    )
    assert period.is_complete is False
    assert period.latest_available_at == available
    assert result.latest_period_complete is False
    assert result.observations_selected == 0
    assert len(result.conflicts) == 1


def test_report_mode_keeps_unaffected_fields_and_periods() -> None:
    conflict_period_end = date(2025, 9, 27)
    prior_period_end = date(2024, 9, 28)
    available = datetime(2025, 10, 31, 20, tzinfo=UTC)
    prior_available = datetime(2024, 11, 1, 20, tzinfo=UTC)
    observations = [
        _observation(
            value="100",
            period_end=conflict_period_end,
            available_at=available,
            accession="0000320193-25-000001",
        ),
        _observation(
            value="101",
            period_end=conflict_period_end,
            available_at=available,
            accession="0000320193-25-000002",
        ),
        _observation(
            field_name="fundamental.assets",
            value="200",
            period_end=conflict_period_end,
            available_at=available,
        ),
        _observation(
            value="50",
            period_end=prior_period_end,
            available_at=prior_available,
        ),
    ]
    result = SecAaplFundamentalPointInTimeService(  # type: ignore[arg-type]
        _Storage(observations)
    ).query(
        _query(
            datetime(2026, 1, 1, tzinfo=UTC),
            ambiguity_policy=SecFundamentalAmbiguityPolicy.REPORT,
        )
    )

    periods = {period.period_end.date(): period for period in result.periods}
    assert set(periods) == {prior_period_end, conflict_period_end}
    assert periods[conflict_period_end].conflict_fields == ("fundamental.revenue",)
    assert [fact.field_name for fact in periods[conflict_period_end].facts] == [
        "fundamental.assets"
    ]
    assert [fact.field_name for fact in periods[prior_period_end].facts] == ["fundamental.revenue"]
    assert periods[prior_period_end].facts[0].value == Decimal("50")
    assert result.observations_selected == 2


def test_report_mode_never_exposes_future_tie_candidates() -> None:
    period_end = date(2025, 9, 27)
    available = datetime(2025, 10, 31, 20, tzinfo=UTC)
    revenue_a = _observation(
        value="100",
        period_end=period_end,
        available_at=available,
        accession="0000320193-25-000001",
    )
    revenue_b = _observation(
        value="101",
        period_end=period_end,
        available_at=available,
        accession="0000320193-25-000002",
    )
    future = _observation(
        value="999",
        period_end=period_end,
        available_at=available + timedelta(days=10),
        accession="0000320193-25-000003",
    )
    service = SecAaplFundamentalPointInTimeService(  # type: ignore[arg-type]
        _Storage([revenue_a, revenue_b, future])
    )

    at_tie = service.query(_query(available, ambiguity_policy=SecFundamentalAmbiguityPolicy.REPORT))
    before_tie = service.query(
        _query(
            available - timedelta(seconds=1),
            ambiguity_policy=SecFundamentalAmbiguityPolicy.REPORT,
        )
    )

    assert len(at_tie.conflicts) == 1
    assert {candidate.value for candidate in at_tie.conflicts[0].candidates} == {
        Decimal("100"),
        Decimal("101"),
    }
    assert all(candidate.available_at <= available for candidate in at_tie.conflicts[0].candidates)
    assert before_tie.conflicts == ()
    assert before_tie.periods == ()
    assert before_tie.has_conflicts is False


def test_report_mode_excludes_later_revision_of_conflicted_group() -> None:
    period_end = date(2025, 9, 27)
    available = datetime(2025, 10, 31, 20, tzinfo=UTC)
    observations = [
        _observation(
            value="100",
            period_end=period_end,
            available_at=available,
            accession="0000320193-25-000001",
        ),
        _observation(
            value="101",
            period_end=period_end,
            available_at=available,
            accession="0000320193-25-000002",
        ),
        _observation(
            value="110",
            period_end=period_end,
            available_at=available + timedelta(days=1),
            accession="0000320193-25-000003",
        ),
    ]
    result = SecAaplFundamentalPointInTimeService(  # type: ignore[arg-type]
        _Storage(observations)
    ).query(
        _query(
            datetime(2026, 1, 1, tzinfo=UTC),
            ambiguity_policy=SecFundamentalAmbiguityPolicy.REPORT,
        )
    )

    assert result.observations_selected == 0
    assert result.observations_superseded == 0
    assert len(result.conflicts) == 1
    assert {candidate.value for candidate in result.conflicts[0].candidates} == {
        Decimal("100"),
        Decimal("101"),
    }
    assert result.conflicts[0].tied_available_at == (available,)


def test_raise_mode_serialization_keeps_legacy_keys() -> None:
    result = SecAaplFundamentalPointInTimeService(  # type: ignore[arg-type]
        _Storage([_observation()])
    ).query(_query(datetime(2026, 1, 1, tzinfo=UTC)))

    payload = result.to_json_dict()

    assert set(payload["query"]) == {
        "asset_id",
        "known_at",
        "frequency",
        "start_period_end",
        "end_period_end",
        "limit",
    }
    assert set(payload) == {
        "query",
        "periods",
        "observations_examined",
        "observations_eligible",
        "observations_selected",
        "observations_superseded",
        "periods_returned",
        "earliest_period_end",
        "latest_period_end",
        "latest_period_complete",
        "traceability_verified",
    }
    assert "conflict_fields" not in payload["periods"][0]


def test_sec_pit_conflicts_and_provenance_revenue_alias_support_and_rejection() -> None:
    revenues_alias = _observation(
        value="125",
        period_end=date(2024, 9, 28),
        available_at=datetime(2024, 11, 1, 20, tzinfo=UTC),
        accession="0000320193-24-000001",
        transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
        record_key_updates={"tag": "Revenues"},
    )
    sales_alias = _observation(
        value="110",
        period_end=date(2023, 9, 30),
        available_at=datetime(2023, 11, 3, 20, tzinfo=UTC),
        accession="0000320193-23-000001",
        transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
        record_key_updates={"tag": "SalesRevenueNet"},
    )
    native_latest = _observation(
        value="140",
        period_end=date(2025, 9, 27),
        available_at=datetime(2025, 10, 31, 20, tzinfo=UTC),
        accession="0000320193-25-000001",
        transformation_version=TRANSFORMATION_VERSION,
    )
    service = SecAaplFundamentalPointInTimeService(  # type: ignore[arg-type]
        _Storage([revenues_alias, sales_alias, native_latest])
    )
    result = service.query(_query(datetime(2026, 1, 1, tzinfo=UTC)))

    assert result.observations_eligible == 3
    assert [
        (period.period_end.date(), period.facts[0].value, period.facts[0].tag)
        for period in result.periods
    ] == [
        (date(2023, 9, 30), Decimal("110"), "SalesRevenueNet"),
        (date(2024, 9, 28), Decimal("125"), "Revenues"),
        (
            date(2025, 9, 27),
            Decimal("140"),
            "RevenueFromContractWithCustomerExcludingAssessedTax",
        ),
    ]

    # Conflicting equal-available_at revisions still fail in RAISE and surface in REPORT.
    tied_rev = _observation(
        value="125",
        period_end=date(2024, 9, 28),
        available_at=datetime(2024, 11, 1, 20, tzinfo=UTC),
        accession="0000320193-24-000001",
        transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
        record_key_updates={"tag": "Revenues"},
    )
    tied_native = _observation(
        value="126",
        period_end=date(2024, 9, 28),
        available_at=datetime(2024, 11, 1, 20, tzinfo=UTC),
        accession="0000320193-24-000002",
        transformation_version=TRANSFORMATION_VERSION,
    )
    tie_service = SecAaplFundamentalPointInTimeService(  # type: ignore[arg-type]
        _Storage([tied_rev, tied_native])
    )
    with pytest.raises(AmbiguousSecFundamentalRevisionError):
        tie_service.query(_query(datetime(2026, 1, 1, tzinfo=UTC)))
    reported = tie_service.query(
        _query(
            datetime(2026, 1, 1, tzinfo=UTC),
            ambiguity_policy=SecFundamentalAmbiguityPolicy.REPORT,
        )
    )
    assert len(reported.conflicts) == 1
    assert reported.conflicts[0].field_name == "fundamental.revenue"

    # Reject invalid alias usage: wrong field, IFRS issuer, native/unknown tag, version mismatch.
    bad_cases = [
        (
            SecAaplFundamentalPointInTimeService(
                _Storage(
                    [
                        _observation(
                            field_name="fundamental.net_income",
                            transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
                            record_key_updates={"tag": "Revenues"},
                        )
                    ]
                )  # type: ignore[arg-type]
            ),
            "fundamental.revenue",
        ),
        (
            SecAaplFundamentalPointInTimeService(
                _Storage(
                    [
                        _observation(
                            transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
                        )
                    ]
                )  # type: ignore[arg-type]
            ),
            "transformation version",
        ),
        (
            SecAaplFundamentalPointInTimeService(
                _Storage(
                    [
                        _observation(
                            transformation_version=TRANSFORMATION_VERSION,
                            record_key_updates={"tag": "Revenues"},
                        )
                    ]
                )  # type: ignore[arg-type]
            ),
            "transformation version",
        ),
        (
            SecAaplFundamentalPointInTimeService(
                _Storage(
                    [
                        _observation(
                            transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
                            record_key_updates={"tag": "OtherRevenueTag"},
                        )
                    ]
                )  # type: ignore[arg-type]
            ),
            "tag",
        ),
        (
            SecIssuerFundamentalPointInTimeService(
                _Storage(
                    [
                        _observation(
                            asset_id="equity:us:tsm",
                            source_id="sec-edgar:tsm:companyfacts",
                            transformation_version=REVENUE_ALIAS_TRANSFORMATION_VERSION,
                            record_key_updates={"taxonomy": "ifrs-full", "tag": "Revenues"},
                        )
                    ]
                ),  # type: ignore[arg-type]
                SecAssetConfiguration(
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
                ),
            ),
            "non-US-GAAP",
        ),
    ]
    for bad_service, match in bad_cases:
        with pytest.raises(MalformedSecFundamentalObservationError, match=match):
            bad_service.query(
                SecFundamentalQuery(
                    asset_id=bad_service.configuration.asset_id,
                    known_at=datetime(2026, 1, 1, tzinfo=UTC),
                    frequency=DataFrequency.ANNUAL,
                )
            )
