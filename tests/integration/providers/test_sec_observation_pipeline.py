"""Integration tests for offline multiissuer SEC observation persistence."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

import investment_analyst.providers.fundamentals.sec_companyfacts_normalizer as normalizer_module
from investment_analyst.core.models import (
    AssetClass,
    DataFrequency,
    DataQuality,
    NormalizedObservation,
    RawRecord,
)
from investment_analyst.core.models.source import SourceReference
from investment_analyst.providers.asset_config import SecAssetConfiguration
from investment_analyst.providers.fundamentals.sec_companyfacts_normalizer import (
    GENERIC_TRANSFORMATION_VERSION,
    SecCompanyFactsNormalizer,
)
from investment_analyst.providers.fundamentals.sec_edgar import SecEdgarClient, SecEdgarIdentity
from investment_analyst.providers.fundamentals.sec_fact_models import (
    DEI_SHARES_TRANSFORMATION_VERSION,
    REVENUE_ALIAS_TRANSFORMATION_VERSION,
)
from investment_analyst.providers.fundamentals.sec_filing_index import SecFilingIndex
from investment_analyst.providers.fundamentals.sec_observation_pipeline import (
    SecAaplObservationPipeline,
    SecIssuerObservationPipeline,
    SecObservationTraceabilityError,
    _validate_candidate,
)
from investment_analyst.providers.fundamentals.sec_raw_records import (
    aapl_sec_configuration,
    create_sec_aapl_asset,
    create_sec_asset,
    get_sec_source_definitions,
    sec_document_to_raw_record,
)
from investment_analyst.providers.http import HttpResponse
from investment_analyst.storage import LocalStorage, RecordNotFoundError, StoragePaths

FIXTURE_DIR = Path("tests/fixtures/sec")
FIRST_RETRIEVAL = datetime(2026, 7, 13, 18, tzinfo=UTC)
NORMALIZED_AT = datetime(2026, 7, 14, 12, tzinfo=UTC)
ANNUAL_ACCN = "0000320193-26-000001"
QUARTERLY_ACCN = "0000320193-26-000002"


class FixtureTransport:
    """Offline transport for two prepared SEC documents."""

    def __init__(self, submissions: bytes, companyfacts: bytes) -> None:
        self._bodies = [submissions, companyfacts]

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        timeout_seconds: float,
    ) -> HttpResponse:
        return HttpResponse(200, self._bodies.pop(0), {}, url)


def _load_fixture(name: str) -> dict[str, object]:
    return json.loads(
        (FIXTURE_DIR / name).read_text(),
        parse_int=str,
        parse_float=str,
    )


def _prepared_documents(
    *,
    marker: str,
    annual_assets: str = "5000",
    configuration: SecAssetConfiguration | None = None,
    native_shares: bool = True,
    dei_shares: str | None = None,
) -> tuple[bytes, bytes]:
    resolved = configuration or aapl_sec_configuration()
    submissions = _load_fixture("aapl_submissions.json")
    recent = submissions["filings"]["recent"]
    recent["acceptanceDateTime"] = [
        "2026-01-30T21:00:00Z",
        "2026-04-30T21:00:00Z",
    ]
    recent["primaryDocument"] = [
        "aapl-20251231x10k.htm",
        "aapl-20260331x10q.htm",
    ]

    def duration(annual: bool, value: str) -> dict[str, str]:
        return {
            "start": "2025-01-01" if annual else "2026-01-01",
            "end": "2025-12-31" if annual else "2026-03-31",
            "val": value,
            "accn": ANNUAL_ACCN if annual else QUARTERLY_ACCN,
            "fy": "2025" if annual else "2026",
            "fp": "FY" if annual else "Q1",
            "form": "10-K" if annual else "10-Q",
            "filed": "2026-01-30" if annual else "2026-04-30",
        }

    def instant(annual: bool, value: str) -> dict[str, str]:
        result = duration(annual, value)
        del result["start"]
        return result

    companyfacts = _load_fixture("aapl_companyfacts.json")
    companyfacts["description"] = marker
    us_gaap: dict[str, object] = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {
            "units": {"USD": [duration(True, "1000.25"), duration(False, "260.50")]}
        },
        "NetIncomeLoss": {"units": {"USD": [duration(True, "200.10"), duration(False, "52.25")]}},
        "Assets": {"units": {"USD": [instant(True, annual_assets), instant(False, "5100")]}},
        "Liabilities": {"units": {"USD": [instant(True, "3000"), instant(False, "3050")]}},
        "StockholdersEquity": {"units": {"USD": [instant(True, "2000"), instant(False, "2050")]}},
        "EarningsPerShareDiluted": {
            "units": {"USD/shares": [duration(True, "5.10"), duration(False, "1.30")]}
        },
        "WeightedAverageNumberOfDilutedSharesOutstanding": {
            "units": {"shares": [duration(True, "100"), duration(False, "90")]}
        },
    }
    if native_shares:
        us_gaap["CommonStockSharesOutstanding"] = {
            "units": {"shares": [instant(True, "95"), instant(False, "85")]}
        }
    dei: dict[str, object] = companyfacts["facts"]["dei"]  # type: ignore[assignment]
    if dei_shares is not None:
        dei = {
            "EntityCommonStockSharesOutstanding": {"units": {"shares": [instant(True, dei_shares)]}}
        }
    companyfacts["facts"] = {"us-gaap": us_gaap, "dei": dei}
    if resolved.asset_id != aapl_sec_configuration().asset_id:
        submissions = json.loads(json.dumps(submissions).replace("0000320193", resolved.cik))
        submissions["cik"] = resolved.cik
        submissions["name"] = resolved.name
        submissions["tickers"] = [resolved.ticker]
        companyfacts = json.loads(json.dumps(companyfacts).replace("0000320193", resolved.cik))
        companyfacts["entityName"] = resolved.name
    return (
        json.dumps(submissions, separators=(",", ":"), sort_keys=True).encode(),
        json.dumps(companyfacts, separators=(",", ":"), sort_keys=True).encode(),
    )


def _store_snapshots(
    storage: LocalStorage,
    *,
    retrieved_at: datetime,
    marker: str,
    annual_assets: str = "5000",
    configuration: SecAssetConfiguration | None = None,
    native_shares: bool = True,
    dei_shares: str | None = None,
) -> tuple[RawRecord, RawRecord]:
    resolved = configuration or aapl_sec_configuration()
    submissions, companyfacts = _prepared_documents(
        marker=marker,
        annual_assets=annual_assets,
        configuration=resolved,
        native_shares=native_shares,
        dei_shares=dei_shares,
    )
    client = SecEdgarClient(
        FixtureTransport(submissions, companyfacts),
        SecEdgarIdentity("Investment Analyst integration@example.com"),
        cik=resolved.cik,
        ticker=resolved.ticker,
        sleep=lambda _: None,
        clock=lambda: retrieved_at,
    )
    records = tuple(
        sec_document_to_raw_record(document, resolved)
        for document in client.fetch_issuer_documents().documents
    )
    asset = (
        create_sec_aapl_asset()
        if resolved.asset_id == aapl_sec_configuration().asset_id
        else create_sec_asset(resolved)
    )
    storage.assets.upsert(asset)
    for source in get_sec_source_definitions(resolved):
        storage.sources.upsert(source)
    for record in records:
        try:
            storage.raw_records.get(record.record_id)
        except RecordNotFoundError:
            storage.raw_records.save(record)
    return records


def _store_market_observation(storage: LocalStorage) -> NormalizedObservation:
    timestamp = datetime(2026, 7, 10, tzinfo=UTC)
    raw = RawRecord(
        asset_id="crypto:btc-usd",
        source=SourceReference(
            source_id="simulated:daily-bars",
            retrieved_at=timestamp,
            checksum_sha256="c" * 64,
        ),
        event_time=timestamp,
        available_at=timestamp,
        received_at=timestamp,
        payload={"simulated": "true"},
        schema_version="simulated-bars-v1",
    )
    storage.raw_records.save(raw)
    observation = NormalizedObservation(
        raw_record_id=raw.record_id,
        asset_id="crypto:btc-usd",
        field_name="close",
        value="100",
        unit="USD",
        frequency=DataFrequency.DAY_1,
        observed_at=timestamp,
        available_at=timestamp,
        normalized_at=timestamp,
        source=raw.source,
        quality=DataQuality.VALID,
        transformation_version="simulated-normalizer-v1",
    )
    storage.observations.save(observation)
    return observation


def test_pipeline_creates_reuses_and_versions_observations(tmp_path: Path) -> None:
    with LocalStorage(StoragePaths.from_root(tmp_path)) as storage:
        market_observation = _store_market_observation(storage)
        _store_snapshots(
            storage,
            retrieved_at=FIRST_RETRIEVAL,
            marker="first synthetic snapshot",
        )
        pipeline = SecAaplObservationPipeline(
            storage,
            SecCompanyFactsNormalizer(),
            clock=lambda: NORMALIZED_AT,
        )
        first = pipeline.run()

        assert first.filings_indexed == 2
        assert first.facts_selected == 16
        assert first.observations_created == 16
        assert first.observations_reused == 0
        assert first.annual_count == 8
        assert first.quarterly_count == 8
        assert first.raw_records_created == 0
        assert first.metric_results_created == 0
        assert first.diagnostics_created == 0
        assert first.traceability_verified is True
        first_ids = {
            item.observation_id for item in storage.observations.list(asset_id="equity:us:aapl")
        }
        units_by_field = {
            item.field_name: item.unit
            for item in storage.observations.list(asset_id="equity:us:aapl")
        }
        assert units_by_field["fundamental.diluted_earnings_per_share"] == "USD/shares"
        assert units_by_field["fundamental.weighted_average_diluted_shares"] == "shares"
        assert units_by_field["fundamental.shares_outstanding"] == "shares"

        second = pipeline.run()
        assert second.observations_created == 0
        assert second.observations_reused == 16
        assert {
            item.observation_id for item in storage.observations.list(asset_id="equity:us:aapl")
        } == first_ids

        _store_snapshots(
            storage,
            retrieved_at=FIRST_RETRIEVAL + timedelta(hours=1),
            marker="same facts in a newer snapshot",
        )
        same_facts = pipeline.run()
        assert same_facts.observations_created == 0
        assert same_facts.observations_reused == 16

        _store_snapshots(
            storage,
            retrieved_at=FIRST_RETRIEVAL + timedelta(hours=2),
            marker="corrected annual assets",
            annual_assets="5001",
        )
        corrected = pipeline.run()
        assert corrected.observations_created == 1
        assert corrected.observations_reused == 15
        assert len(storage.observations.list(asset_id="equity:us:aapl")) == 17
        assert storage.observations.get(market_observation.observation_id) == market_observation
        assert storage.metric_results.list() == []
        assert storage.diagnostics.list() == []
        assert len(storage.raw_records.list(source_id="sec-edgar:aapl:companyfacts")) == 3
        assert json.loads(json.dumps(corrected.to_json_dict()))["facts_selected"] == 16


def test_observation_pipeline_keeps_two_sec_issuers_isolated(tmp_path: Path) -> None:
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

    with LocalStorage(StoragePaths.from_root(tmp_path)) as storage:
        _store_snapshots(
            storage,
            retrieved_at=FIRST_RETRIEVAL,
            marker="Apple snapshot",
        )
        apple_pipeline = SecAaplObservationPipeline(
            storage,
            SecCompanyFactsNormalizer(),
            clock=lambda: NORMALIZED_AT,
        )
        apple_summary = apple_pipeline.run()

        _store_snapshots(
            storage,
            retrieved_at=FIRST_RETRIEVAL,
            marker="AMD snapshot",
            configuration=amd,
        )
        amd_pipeline = SecIssuerObservationPipeline(
            storage,
            SecCompanyFactsNormalizer(amd),
            configuration=amd,
            clock=lambda: NORMALIZED_AT,
        )
        amd_first = amd_pipeline.run()
        amd_second = amd_pipeline.run()

        apple_observations = storage.observations.list(asset_id="equity:us:aapl")
        amd_observations = storage.observations.list(asset_id=amd.asset_id)
        assert apple_summary.observations_created == 16
        assert amd_first.observations_created == 16
        assert amd_second.observations_created == 0
        assert amd_second.observations_reused == 16
        assert len(apple_observations) == 16
        assert len(amd_observations) == 16
        assert {item.observation_id for item in apple_observations}.isdisjoint(
            {item.observation_id for item in amd_observations}
        )
        assert {item.source.source_id for item in amd_observations} == {amd.companyfacts_source_id}
        assert storage.metric_results.list() == []
        assert storage.diagnostics.list() == []


def test_pipeline_persists_dei_annual_shares_when_native_is_absent(tmp_path: Path) -> None:
    with LocalStorage(StoragePaths.from_root(tmp_path)) as storage:
        _store_snapshots(
            storage,
            retrieved_at=FIRST_RETRIEVAL,
            marker="DEI-only annual shares",
            native_shares=False,
            dei_shares="123456",
        )
        pipeline = SecAaplObservationPipeline(
            storage,
            SecCompanyFactsNormalizer(),
            clock=lambda: NORMALIZED_AT,
        )
        first = pipeline.run()

        shares = storage.observations.list(
            asset_id="equity:us:aapl",
            field_names={"fundamental.shares_outstanding"},
        )
        assert first.observations_created == 15
        assert len(shares) == 1
        observation = shares[0]
        record_key = json.loads(observation.source.record_key or "{}")
        assert observation.value == Decimal("123456")
        assert observation.unit == "shares"
        assert observation.frequency is DataFrequency.ANNUAL
        assert observation.transformation_version == DEI_SHARES_TRANSFORMATION_VERSION
        assert record_key["taxonomy"] == "dei"
        assert record_key["tag"] == "EntityCommonStockSharesOutstanding"
        assert record_key["unit"] == "shares"
        assert record_key["period"] == "2025-12-31"
        assert first.field_counts["fundamental.shares_outstanding"] == 1

        second = pipeline.run()
        assert second.observations_created == 0
        assert second.observations_reused == 15

    reopened_storage = LocalStorage(storage.paths)
    with reopened_storage:
        replay = SecAaplObservationPipeline(
            reopened_storage,
            SecCompanyFactsNormalizer(),
            clock=lambda: NORMALIZED_AT + timedelta(days=1),
        ).run()
        assert replay.observations_created == 0
        assert replay.observations_reused == 15
        assert reopened_storage.observations.get(observation.observation_id) == observation


def test_sec_revenue_context_coverage_in_pipeline_and_validation_cost(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    annual_accn = "0000002488-26-000001"
    quarterly_accn = "0000002488-26-000002"
    submissions_doc = {
        "cik": amd.cik,
        "name": amd.name,
        "tickers": ["AMD"],
        "exchanges": ["NASDAQ"],
        "filings": {
            "recent": {
                "accessionNumber": [annual_accn, quarterly_accn],
                "filingDate": ["2026-01-30", "2026-04-30"],
                "reportDate": ["2025-12-31", "2026-03-31"],
                "acceptanceDateTime": [
                    "2026-01-30T21:00:00Z",
                    "2026-04-30T21:00:00Z",
                ],
                "form": ["10-K", "10-Q"],
                "primaryDocument": ["amd-10k.htm", "amd-10q.htm"],
            },
            "files": [],
        },
    }
    companyfacts_doc = {
        "cik": amd.cik,
        "entityName": amd.name,
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [
                            {
                                "start": "2026-01-01",
                                "end": "2026-03-31",
                                "val": "260.50",
                                "accn": quarterly_accn,
                                "fy": "2026",
                                "fp": "Q1",
                                "form": "10-Q",
                                "filed": "2026-04-30",
                            }
                        ]
                    }
                },
                "Revenues": {
                    "units": {
                        "USD": [
                            {
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "val": "1000.25",
                                "accn": annual_accn,
                                "fy": "2025",
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2026-01-30",
                            },
                            # Divergent alias on quarterly context where native exists -> skipped.
                            {
                                "start": "2026-01-01",
                                "end": "2026-03-31",
                                "val": "275.00",
                                "accn": quarterly_accn,
                                "fy": "2026",
                                "fp": "Q1",
                                "form": "10-Q",
                                "filed": "2026-04-30",
                            },
                        ]
                    }
                },
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            {
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "val": "200.10",
                                "accn": annual_accn,
                                "fy": "2025",
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2026-01-30",
                            }
                        ]
                    }
                },
            }
        },
    }

    with LocalStorage(StoragePaths.from_root(tmp_path / "run_one")) as storage:
        storage.assets.upsert(create_sec_asset(amd))
        for source in get_sec_source_definitions(amd):
            storage.sources.upsert(source)
        # Seed 10x foreign raw records to prove zero foreign raw hydrations during run.
        foreign = SecAssetConfiguration(
            asset_id="equity:us:nvda",
            cik="0001045810",
            ticker="NVDA",
            submissions_source_id="sec-edgar:nvda:submissions",
            companyfacts_source_id="sec-edgar:nvda:companyfacts",
            name="NVIDIA Corp",
            asset_class=AssetClass.EQUITY,
            quote_currency="USD",
            exchange="NASDAQ",
        )
        storage.assets.upsert(create_sec_asset(foreign))
        for source in get_sec_source_definitions(foreign):
            storage.sources.upsert(source)
        for index in range(10):
            ts = FIRST_RETRIEVAL + timedelta(seconds=index)
            storage.raw_records.save(
                RawRecord(
                    record_id=uuid4(),
                    asset_id=foreign.asset_id,
                    source=SourceReference(
                        source_id=foreign.companyfacts_source_id,
                        retrieved_at=ts,
                        raw_uri="https://data.sec.gov/foreign.json",
                        checksum_sha256="f" * 64,
                    ),
                    event_time=ts,
                    available_at=ts,
                    received_at=ts,
                    payload={"document_type": "company_facts"},
                    schema_version="sec-edgar-companyfacts-snapshot-v1",
                )
            )
        client = SecEdgarClient(
            FixtureTransport(
                json.dumps(submissions_doc).encode(),
                json.dumps(companyfacts_doc).encode(),
            ),
            SecEdgarIdentity("Investment Analyst integration@example.com"),
            cik=amd.cik,
            ticker=amd.ticker,
            sleep=lambda _: None,
            clock=lambda: FIRST_RETRIEVAL,
        )
        for document in client.fetch_issuer_documents().documents:
            storage.raw_records.save(sec_document_to_raw_record(document, amd))

        calls = {"cf_validate": 0, "index_build": 0}
        orig_cf_validate = normalizer_module._validate_companyfacts_record
        orig_index_build = SecFilingIndex.from_raw_record

        def counted_cf(*args: object, **kwargs: object) -> object:
            calls["cf_validate"] += 1
            return orig_cf_validate(*args, **kwargs)  # type: ignore[arg-type]

        def counted_idx(*args: object, **kwargs: object) -> SecFilingIndex:
            calls["index_build"] += 1
            return orig_index_build(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(normalizer_module, "_validate_companyfacts_record", counted_cf)
        monkeypatch.setattr(SecFilingIndex, "from_raw_record", counted_idx)

        pipeline = SecIssuerObservationPipeline(
            storage,
            SecCompanyFactsNormalizer(amd),
            configuration=amd,
            clock=lambda: NORMALIZED_AT,
        )
        first = pipeline.run()
        assert calls == {"cf_validate": 1, "index_build": 1}
        assert first.observations_created == 3
        assert first.skipped_counts["conflicting_native_revenue:Revenues"] == 1

        revenues = storage.observations.list(
            asset_id=amd.asset_id,
            field_names={"fundamental.revenue"},
        )
        by_freq = {item.frequency: item for item in revenues}
        assert by_freq[DataFrequency.ANNUAL].value == Decimal("1000.25")
        assert (
            by_freq[DataFrequency.ANNUAL].transformation_version
            == REVENUE_ALIAS_TRANSFORMATION_VERSION
        )
        assert (
            json.loads(by_freq[DataFrequency.ANNUAL].source.record_key or "{}")["tag"] == "Revenues"
        )
        assert by_freq[DataFrequency.QUARTERLY].value == Decimal("260.50")
        assert (
            by_freq[DataFrequency.QUARTERLY].transformation_version
            == GENERIC_TRANSFORMATION_VERSION
        )

        # Replay on same cut hits idempotence with single validation.
        calls.update({"cf_validate": 0, "index_build": 0})
        replay = pipeline.run()
        assert replay.observations_created == 0
        assert replay.observations_reused == 3
        assert calls == {"cf_validate": 1, "index_build": 1}

        # Invalid alias metadata fails _validate_candidate fail-closed.
        income_obs = storage.observations.list(
            asset_id=amd.asset_id,
            field_names={"fundamental.net_income"},
        )[0]
        bad_income = income_obs.model_copy(
            update={"transformation_version": REVENUE_ALIAS_TRANSFORMATION_VERSION}
        )
        with pytest.raises(SecObservationTraceabilityError, match="transformation version"):
            _validate_candidate(
                bad_income,
                NORMALIZED_AT,
                configuration=amd,
                transformation_version=GENERIC_TRANSFORMATION_VERSION,
            )
