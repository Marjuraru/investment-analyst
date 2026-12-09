"""Tests for exact Apple SEC Company Facts selection and observation conversion."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

import investment_analyst.providers.fundamentals.sec_companyfacts_normalizer as normalizer_module
from investment_analyst.core.models import AssetClass, DataFrequency, RawRecord, SourceReference
from investment_analyst.providers.asset_config import (
    SecAccountingStandard,
    SecAssetConfiguration,
)
from investment_analyst.providers.fundamentals.sec_companyfacts_normalizer import (
    GENERIC_TRANSFORMATION_VERSION,
    IFRS_TRANSFORMATION_VERSION,
    ConflictingSecFactError,
    MalformedSecCompanyFactsError,
    SecCompanyFactsNormalizationError,
    SecCompanyFactsNormalizer,
    sec_fact_to_observation,
    sec_fact_to_observation_from_pair,
    sec_transformation_version,
    validate_sec_snapshot_pair,
)
from investment_analyst.providers.fundamentals.sec_fact_models import (
    ASSET_ID,
    COMPANYFACTS_SCHEMA_VERSION,
    COMPANYFACTS_SOURCE_ID,
    DEI_SHARES_TRANSFORMATION_VERSION,
    REVENUE_ALIAS_TRANSFORMATION_VERSION,
    SEC_RESEARCH_FACT_DEFINITIONS,
    SUBMISSIONS_SCHEMA_VERSION,
    SUBMISSIONS_SOURCE_ID,
    SecFactPeriodType,
)
from investment_analyst.providers.fundamentals.sec_filing_index import SecFilingIndex
from investment_analyst.providers.fundamentals.sec_query_models import (
    allowed_sec_fundamental_fields,
)

RETRIEVED_AT = datetime(2026, 7, 13, 18, tzinfo=UTC)
NORMALIZED_AT = RETRIEVED_AT + timedelta(hours=1)
ANNUAL_ACCN = "0000320193-26-000001"
QUARTERLY_ACCN = "0000320193-26-000002"


def _submissions_document() -> dict[str, object]:
    return {
        "cik": "0000320193",
        "name": "Apple Inc.",
        "tickers": ["AAPL"],
        "exchanges": ["Nasdaq"],
        "filings": {
            "recent": {
                "accessionNumber": [ANNUAL_ACCN, QUARTERLY_ACCN],
                "filingDate": ["2026-01-30", "2026-04-30"],
                "reportDate": ["2025-12-31", "2026-03-31"],
                "acceptanceDateTime": [
                    "2026-01-30T21:00:00Z",
                    "2026-04-30T21:00:00Z",
                ],
                "form": ["10-K", "10-Q"],
                "primaryDocument": [
                    "aapl-20251231x10k.htm",
                    "aapl-20260331x10q.htm",
                ],
            },
            "files": [],
        },
    }


def _duration_fact(
    *,
    annual: bool,
    value: str,
    tag_frame: str | None = None,
) -> dict[str, object]:
    result: dict[str, object] = {
        "start": "2025-01-01" if annual else "2026-01-01",
        "end": "2025-12-31" if annual else "2026-03-31",
        "val": value,
        "accn": ANNUAL_ACCN if annual else QUARTERLY_ACCN,
        "fy": "2025" if annual else "2026",
        "fp": "FY" if annual else "Q1",
        "form": "10-K" if annual else "10-Q",
        "filed": "2026-01-30" if annual else "2026-04-30",
    }
    if tag_frame is not None:
        result["frame"] = tag_frame
    return result


def _instant_fact(*, annual: bool, value: str) -> dict[str, object]:
    return {
        "end": "2025-12-31" if annual else "2026-03-31",
        "val": value,
        "accn": ANNUAL_ACCN if annual else QUARTERLY_ACCN,
        "fy": "2025" if annual else "2026",
        "fp": "FY" if annual else "Q1",
        "form": "10-K" if annual else "10-Q",
        "filed": "2026-01-30" if annual else "2026-04-30",
    }


def _company_document() -> dict[str, object]:
    concepts = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": [
            _duration_fact(annual=True, value="1000.25"),
            _duration_fact(annual=False, value="260.50"),
        ],
        "NetIncomeLoss": [
            _duration_fact(annual=True, value="200.10"),
            _duration_fact(annual=False, value="52.25"),
        ],
        "Assets": [
            _instant_fact(annual=True, value="5000"),
            _instant_fact(annual=False, value="5100"),
        ],
        "Liabilities": [
            _instant_fact(annual=True, value="3000"),
            _instant_fact(annual=False, value="3050"),
        ],
        "StockholdersEquity": [
            _instant_fact(annual=True, value="2000"),
            _instant_fact(annual=False, value="2050"),
        ],
    }
    return {
        "cik": "0000320193",
        "entityName": "Apple Inc.",
        "facts": {
            "us-gaap": {tag: {"units": {"USD": facts}} for tag, facts in concepts.items()},
            "dei": {"Synthetic": {"units": {"USD": []}}},
        },
    }


def _company_document_with_research_facts() -> dict[str, object]:
    document = _company_document()
    us_gaap = document["facts"]["us-gaap"]
    for position, definition in enumerate(SEC_RESEARCH_FACT_DEFINITIONS, start=1):
        if definition.period_type is SecFactPeriodType.DURATION:
            facts = [
                _duration_fact(annual=True, value=str(1000 + position)),
                _duration_fact(annual=False, value=str(200 + position)),
            ]
        else:
            facts = [
                _instant_fact(annual=True, value=str(5000 + position)),
                _instant_fact(annual=False, value=str(5100 + position)),
            ]
        us_gaap[definition.tag] = {"units": {definition.unit: facts}}
    return document


def _record(
    *,
    source_id: str,
    schema_version: str,
    document_type: str,
    document: dict[str, object],
    record_id=None,
    retrieved_at: datetime = RETRIEVED_AT,
    checksum: str = "a" * 64,
    asset_id: str = ASSET_ID,
    cik: str = "0000320193",
    entity_name: str = "Apple Inc.",
) -> RawRecord:
    return RawRecord(
        record_id=record_id or uuid4(),
        asset_id=asset_id,
        source=SourceReference(
            source_id=source_id,
            retrieved_at=retrieved_at,
            raw_uri=f"https://data.sec.gov/{document_type}.json",
            checksum_sha256=checksum,
        ),
        event_time=retrieved_at,
        available_at=retrieved_at,
        received_at=retrieved_at,
        payload={
            "document_type": document_type,
            "cik": cik,
            "entity_name": entity_name,
            "document": document,
        },
        schema_version=schema_version,
    )


def _submissions(**overrides: object) -> RawRecord:
    values = {
        "source_id": SUBMISSIONS_SOURCE_ID,
        "schema_version": SUBMISSIONS_SCHEMA_VERSION,
        "document_type": "submissions",
        "document": _submissions_document(),
    }
    values.update(overrides)
    return _record(**values)


def _company(**overrides: object) -> RawRecord:
    values = {
        "source_id": COMPANYFACTS_SOURCE_ID,
        "schema_version": COMPANYFACTS_SCHEMA_VERSION,
        "document_type": "company_facts",
        "document": _company_document(),
    }
    values.update(overrides)
    return _record(**values)


def test_extracts_all_five_annual_and_quarterly_fields() -> None:
    result = SecCompanyFactsNormalizer().extract(
        _company(),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )

    assert result.facts_examined == 10
    assert result.facts_selected == 10
    assert result.annual_count == 5
    assert result.quarterly_count == 5
    assert {field_name for field_name, count in result.field_counts.items() if count} == {
        "fundamental.revenue",
        "fundamental.net_income",
        "fundamental.assets",
        "fundamental.liabilities",
        "fundamental.stockholders_equity",
    }
    assert all(result.field_counts[item.field_name] == 0 for item in SEC_RESEARCH_FACT_DEFINITIONS)
    assert {fact.value for fact in result.facts} >= {Decimal("1000.25"), Decimal("260.50")}


def test_normalizer_isolates_a_second_sec_issuer_and_versions_its_observations() -> None:
    configuration = SecAssetConfiguration(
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

    def amd_document(document: dict[str, object]) -> dict[str, object]:
        serialized = json.dumps(document).replace("0000320193", configuration.cik)
        result = json.loads(serialized)
        if "name" in result:
            result["name"] = configuration.name
            result["tickers"] = [configuration.ticker]
        if "entityName" in result:
            result["entityName"] = configuration.name
        return result

    submissions = _record(
        source_id=configuration.submissions_source_id,
        schema_version=SUBMISSIONS_SCHEMA_VERSION,
        document_type="submissions",
        document=amd_document(_submissions_document()),
        asset_id=configuration.asset_id,
        cik=configuration.cik,
        entity_name=configuration.name,
    )
    companyfacts = _record(
        source_id=configuration.companyfacts_source_id,
        schema_version=COMPANYFACTS_SCHEMA_VERSION,
        document_type="company_facts",
        document=amd_document(_company_document()),
        asset_id=configuration.asset_id,
        cik=configuration.cik,
        entity_name=configuration.name,
    )
    normalizer = SecCompanyFactsNormalizer(configuration)

    extraction = normalizer.extract(
        companyfacts,
        submissions,
        normalized_at=NORMALIZED_AT,
    )
    observation = sec_fact_to_observation(
        extraction.facts[0],
        companyfacts,
        submissions,
        normalized_at=NORMALIZED_AT,
        configuration=configuration,
    )

    assert extraction.facts_selected == 10
    assert {fact.asset_id for fact in extraction.facts} == {configuration.asset_id}
    assert observation.asset_id == configuration.asset_id
    assert observation.source.source_id == configuration.companyfacts_source_id
    assert observation.transformation_version == GENERIC_TRANSFORMATION_VERSION
    with pytest.raises(MalformedSecCompanyFactsError, match="configured asset"):
        SecCompanyFactsNormalizer().extract(
            companyfacts,
            submissions,
            normalized_at=NORMALIZED_AT,
        )


@pytest.mark.parametrize("annual_form", ["20-F", "40-F"])
def test_normalizer_selects_annual_ifrs_profile_for_foreign_issuer(
    annual_form: str,
) -> None:
    configuration = SecAssetConfiguration(
        asset_id="equity:us:bvn",
        cik="0001013131",
        ticker="BVN",
        submissions_source_id="sec-edgar:bvn:submissions",
        companyfacts_source_id="sec-edgar:bvn:companyfacts",
        name="Compañía de Minas Buenaventura S.A.A.",
        asset_class=AssetClass.EQUITY,
        quote_currency="USD",
        exchange="NYSE",
        accounting_standard=SecAccountingStandard.IFRS,
    )
    accession = "0001104659-26-053101"
    entity_name = "BUENAVENTURA MINING CO INC"
    submissions_document = {
        "cik": configuration.cik,
        "name": entity_name,
        "tickers": [configuration.ticker],
        "exchanges": ["NYSE"],
        "filings": {
            "recent": {
                "accessionNumber": [accession, "0001104659-26-020915"],
                "filingDate": ["2026-04-30", "2026-02-26"],
                "reportDate": ["2025-12-31", "2025-12-31"],
                "acceptanceDateTime": [
                    "2026-04-30T20:00:00Z",
                    "2026-02-26T20:00:00Z",
                ],
                "form": [annual_form, "6-K"],
                "primaryDocument": ["foreign-annual.htm", "foreign-6k.htm"],
            },
            "files": [],
        },
    }

    def duration(value: str) -> dict[str, object]:
        return {
            "start": "2025-01-01",
            "end": "2025-12-31",
            "val": value,
            "accn": accession,
            "fy": 2025,
            "fp": "FY",
            "form": annual_form,
            "filed": "2026-04-30",
        }

    def instant(value: str) -> dict[str, object]:
        return {
            "end": "2025-12-31",
            "val": value,
            "accn": accession,
            "fy": 2025,
            "fp": "FY",
            "form": annual_form,
            "filed": "2026-04-30",
        }

    concepts = {
        "Revenue": duration("1329400000"),
        "ProfitLoss": duration("402500000"),
        "Assets": instant("6020000000"),
        "Liabilities": instant("2210000000"),
        "EquityAttributableToOwnersOfParent": instant("3675000000"),
    }
    company_document = {
        "cik": configuration.cik,
        "entityName": entity_name,
        "facts": {
            "ifrs-full": {tag: {"units": {"USD": [fact]}} for tag, fact in concepts.items()},
            "dei": {
                "EntityCommonStockSharesOutstanding": {
                    "units": {"shares": [instant("25932733242")]}
                }
            },
            "us-gaap": {},
        },
    }
    submissions = _record(
        source_id=configuration.submissions_source_id,
        schema_version=SUBMISSIONS_SCHEMA_VERSION,
        document_type="submissions",
        document=submissions_document,
        asset_id=configuration.asset_id,
        cik=configuration.cik,
        entity_name=entity_name,
    )
    companyfacts = _record(
        source_id=configuration.companyfacts_source_id,
        schema_version=COMPANYFACTS_SCHEMA_VERSION,
        document_type="company_facts",
        document=company_document,
        asset_id=configuration.asset_id,
        cik=configuration.cik,
        entity_name=entity_name,
    )
    normalizer = SecCompanyFactsNormalizer(configuration)

    extraction = normalizer.extract(
        companyfacts,
        submissions,
        normalized_at=NORMALIZED_AT,
    )
    observation = sec_fact_to_observation(
        extraction.facts[0],
        companyfacts,
        submissions,
        normalized_at=NORMALIZED_AT,
        configuration=configuration,
    )

    assert extraction.facts_selected == 6
    assert extraction.annual_count == 6
    assert extraction.quarterly_count == 0
    assert {fact.taxonomy for fact in extraction.facts} == {"ifrs-full", "dei"}
    assert {fact.form for fact in extraction.facts} == {annual_form}
    assert observation.transformation_version == IFRS_TRANSFORMATION_VERSION
    dei_shares = next(
        fact for fact in extraction.facts if fact.field_name == "fundamental.shares_outstanding"
    )
    assert dei_shares.taxonomy == "dei"
    assert dei_shares.tag == "EntityCommonStockSharesOutstanding"
    assert dei_shares.unit == "shares"
    assert dei_shares.value == Decimal("25932733242")
    dei_observation = sec_fact_to_observation(
        dei_shares,
        companyfacts,
        submissions,
        normalized_at=NORMALIZED_AT,
        configuration=configuration,
    )
    assert dei_observation.transformation_version == DEI_SHARES_TRANSFORMATION_VERSION


def _dei_annual_fact(value: str, **overrides: object) -> dict[str, object]:
    result: dict[str, object] = {
        "end": "2025-12-31",
        "val": value,
        "accn": ANNUAL_ACCN,
        "fy": "2025",
        "fp": "FY",
        "form": "10-K",
        "filed": "2026-01-30",
    }
    result.update(overrides)
    return result


def _with_dei_shares(
    document: dict[str, object],
    facts: list[dict[str, object]],
    *,
    unit: str = "shares",
) -> dict[str, object]:
    document["facts"]["dei"] = {"EntityCommonStockSharesOutstanding": {"units": {unit: facts}}}
    return document


def test_dei_annual_shares_fill_missing_native_and_use_complementary_version() -> None:
    document = _with_dei_shares(
        _company_document(),
        [
            _dei_annual_fact("253715190"),
            _dei_annual_fact(
                "999",
                accn=QUARTERLY_ACCN,
                end="2026-03-31",
                fy="2026",
                fp="Q1",
                form="10-Q",
                filed="2026-04-30",
            ),
        ],
    )
    normalizer = SecCompanyFactsNormalizer()
    company = _company(document=document)
    submissions = _submissions()

    result = normalizer.extract(company, submissions, normalized_at=NORMALIZED_AT)

    shares = [fact for fact in result.facts if fact.field_name == "fundamental.shares_outstanding"]
    assert len(shares) == 1
    fact = shares[0]
    assert fact.taxonomy == "dei"
    assert fact.tag == "EntityCommonStockSharesOutstanding"
    assert fact.unit == "shares"
    assert fact.value == Decimal("253715190")
    assert fact.frequency is DataFrequency.ANNUAL
    assert fact.period_start is None
    assert result.skipped_counts["non_annual_complementary:fundamental.shares_outstanding"] == 1

    observation = sec_fact_to_observation(
        fact,
        company,
        submissions,
        normalized_at=NORMALIZED_AT,
    )
    assert observation.transformation_version == DEI_SHARES_TRANSFORMATION_VERSION
    key = json.loads(observation.source.record_key or "{}")
    assert key["taxonomy"] == "dei"
    assert key["tag"] == "EntityCommonStockSharesOutstanding"
    assert key["unit"] == "shares"
    assert key["period"] == "2025-12-31"
    assert key["accession_number"] == ANNUAL_ACCN

    second_company = _company(
        document=document,
        retrieved_at=RETRIEVED_AT + timedelta(days=1),
        checksum="b" * 64,
    )
    second_fact = next(
        item
        for item in normalizer.extract(
            second_company,
            submissions,
            normalized_at=NORMALIZED_AT + timedelta(days=1),
        ).facts
        if item.field_name == "fundamental.shares_outstanding"
    )
    second_observation = sec_fact_to_observation(
        second_fact,
        second_company,
        submissions,
        normalized_at=NORMALIZED_AT + timedelta(days=1),
    )
    assert observation.observation_id == second_observation.observation_id

    revised_document = _with_dei_shares(
        _company_document(),
        [_dei_annual_fact("253715191")],
    )
    revised_company = _company(document=revised_document)
    revised_fact = next(
        item
        for item in normalizer.extract(
            revised_company,
            submissions,
            normalized_at=NORMALIZED_AT,
        ).facts
        if item.field_name == "fundamental.shares_outstanding"
    )
    revised_observation = sec_fact_to_observation(
        revised_fact,
        revised_company,
        submissions,
        normalized_at=NORMALIZED_AT,
    )
    assert observation.observation_id != revised_observation.observation_id


def test_dei_equal_native_is_not_duplicated_and_native_is_preserved() -> None:
    document = _company_document()
    document["facts"]["us-gaap"]["CommonStockSharesOutstanding"] = {
        "units": {"shares": [_instant_fact(annual=True, value="95")]}
    }
    _with_dei_shares(document, [_dei_annual_fact("95")])

    result = SecCompanyFactsNormalizer().extract(
        _company(document=document),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )

    shares = [fact for fact in result.facts if fact.field_name == "fundamental.shares_outstanding"]
    assert len(shares) == 1
    assert shares[0].taxonomy == "us-gaap"
    assert shares[0].tag == "CommonStockSharesOutstanding"
    assert shares[0].value == Decimal("95")
    assert result.skipped_counts["complementary_matches_native"] == 1


def test_dei_conflict_with_native_shares_is_rejected_without_arbitration() -> None:
    document = _company_document()
    document["facts"]["us-gaap"]["CommonStockSharesOutstanding"] = {
        "units": {"shares": [_instant_fact(annual=True, value="95")]}
    }
    _with_dei_shares(document, [_dei_annual_fact("96")])

    result = SecCompanyFactsNormalizer().extract(
        _company(document=document),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )

    shares = [fact for fact in result.facts if fact.field_name == "fundamental.shares_outstanding"]
    assert len(shares) == 1
    assert shares[0].taxonomy == "us-gaap"
    assert shares[0].value == Decimal("95")
    assert result.skipped_counts["conflicting_native_shares:fundamental.shares_outstanding"] == 1


def test_dei_shares_require_annual_filing_context_and_exact_instant() -> None:
    missing_year = _dei_annual_fact("2")
    missing_year["fy"] = None
    document = _with_dei_shares(
        _company_document(),
        [
            _dei_annual_fact("1", end="2025-12-30"),
            missing_year,
            _dei_annual_fact("3", start="2025-01-01"),
        ],
    )

    result = SecCompanyFactsNormalizer().extract(
        _company(document=document),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )

    assert result.skipped_counts["report_date_mismatch"] == 1
    assert result.skipped_counts["missing_fiscal_year"] == 1
    assert result.skipped_counts["unexpected_period_start"] == 1
    assert not [
        fact for fact in result.facts if fact.field_name == "fundamental.shares_outstanding"
    ]


def test_dei_wrong_unit_missing_concept_and_future_acceptance_are_explicit() -> None:
    wrong_unit_document = _with_dei_shares(
        _company_document(),
        [_dei_annual_fact("1")],
        unit="USD",
    )
    wrong_unit = SecCompanyFactsNormalizer().extract(
        _company(document=wrong_unit_document),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )
    assert wrong_unit.skipped_counts["missing_expected_unit:fundamental.shares_outstanding"] == 1

    missing_concept_document = _company_document()
    missing_concept_document["facts"]["dei"] = {}
    missing_concept = SecCompanyFactsNormalizer().extract(
        _company(document=missing_concept_document),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )
    assert (
        missing_concept.skipped_counts[
            "missing_complementary_concept:fundamental.shares_outstanding"
        ]
        == 1
    )

    future_document = _with_dei_shares(
        _company_document(),
        [_dei_annual_fact("4")],
    )
    future = SecCompanyFactsNormalizer().extract(
        _company(document=future_document),
        _submissions(),
        normalized_at=datetime(2026, 1, 30, 20, tzinfo=UTC),
    )
    assert future.skipped_counts["future_acceptance"] >= 1
    assert not [
        fact for fact in future.facts if fact.field_name == "fundamental.shares_outstanding"
    ]


def test_dei_non_positive_values_are_skipped_with_explicit_reason() -> None:
    document = _with_dei_shares(
        _company_document(),
        [_dei_annual_fact("0"), _dei_annual_fact("-1")],
    )

    result = SecCompanyFactsNormalizer().extract(
        _company(document=document),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )

    assert result.skipped_counts["non_positive_complementary:fundamental.shares_outstanding"] == 2
    assert not [
        fact for fact in result.facts if fact.field_name == "fundamental.shares_outstanding"
    ]


def test_extracts_additional_research_catalog_without_expanding_core_query() -> None:
    result = SecCompanyFactsNormalizer().extract(
        _company(document=_company_document_with_research_facts()),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )

    expected_total_fields = 5 + len(SEC_RESEARCH_FACT_DEFINITIONS)
    assert result.facts_examined == expected_total_fields * 2
    assert result.facts_selected == expected_total_fields * 2
    assert result.annual_count == expected_total_fields
    assert result.quarterly_count == expected_total_fields
    assert all(result.field_counts[item.field_name] == 2 for item in SEC_RESEARCH_FACT_DEFINITIONS)
    units = {fact.field_name: fact.unit for fact in result.facts}
    assert units["fundamental.diluted_earnings_per_share"] == "USD/shares"
    assert units["fundamental.weighted_average_diluted_shares"] == "shares"
    assert units["fundamental.shares_outstanding"] == "shares"
    assert set(allowed_sec_fundamental_fields()) == {
        "fundamental.revenue",
        "fundamental.net_income",
        "fundamental.assets",
        "fundamental.liabilities",
        "fundamental.stockholders_equity",
    }


def test_excludes_ytd_comparatives_q4_and_non_usd() -> None:
    document = _company_document()
    revenue = document["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]
    revenue["units"]["USD"].extend(
        [
            {
                **_duration_fact(annual=False, value="500"),
                "start": "2025-10-01",
                "end": "2025-12-31",
                "accn": ANNUAL_ACCN,
                "fy": "2025",
                "fp": "Q4",
                "form": "10-K",
                "filed": "2026-01-30",
            },
            {**_duration_fact(annual=False, value="520"), "start": "2025-10-01"},
            {**_duration_fact(annual=False, value="600"), "start": "2025-10-01"},
            {**_duration_fact(annual=False, value="700"), "start": "2025-07-01"},
        ]
    )
    revenue["units"]["EUR"] = [_duration_fact(annual=True, value="999")]

    result = SecCompanyFactsNormalizer().extract(
        _company(document=document),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )

    revenue_facts = [fact for fact in result.facts if fact.field_name == "fundamental.revenue"]
    assert len(revenue_facts) == 2
    assert result.skipped_counts["unsupported_fiscal_period"] >= 1
    assert result.skipped_counts["non_discrete_quarter_duration"] >= 3


def test_metadata_mismatches_and_missing_accession_are_skipped() -> None:
    document = _company_document()
    assets = document["facts"]["us-gaap"]["Assets"]["units"]["USD"]
    assets.extend(
        [
            {**_instant_fact(annual=True, value="1"), "accn": "missing"},
            {**_instant_fact(annual=True, value="2"), "form": "10-Q"},
            {**_instant_fact(annual=True, value="3"), "filed": "2026-01-31"},
            {**_instant_fact(annual=True, value="4"), "end": "2025-12-30"},
        ]
    )

    result = SecCompanyFactsNormalizer().extract(
        _company(document=document),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )

    assert result.skipped_counts["missing_filing_metadata"] == 1
    assert result.skipped_counts["form_mismatch"] == 1
    assert result.skipped_counts["filed_date_mismatch"] == 1
    assert result.skipped_counts["report_date_mismatch"] == 1


def test_missing_fiscal_period_is_counted_and_skipped() -> None:
    document = _company_document()
    assets = document["facts"]["us-gaap"]["Assets"]["units"]["USD"]
    assets.extend(
        [
            {**_instant_fact(annual=True, value="1"), "fp": None},
            {**_instant_fact(annual=True, value="2"), "fp": " "},
        ]
    )

    result = SecCompanyFactsNormalizer().extract(
        _company(document=document),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )

    assert result.skipped_counts["missing_fiscal_period"] == 2
    assert result.facts_selected == 10


def test_missing_tag_and_invalid_value_handling() -> None:
    missing = _company_document()
    del missing["facts"]["us-gaap"]["NetIncomeLoss"]
    result = SecCompanyFactsNormalizer().extract(
        _company(document=missing),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )
    assert result.field_counts["fundamental.net_income"] == 0
    assert result.skipped_counts["missing_concept:fundamental.net_income"] == 1

    invalid = _company_document()
    invalid["facts"]["us-gaap"]["Assets"]["units"]["USD"][0]["val"] = "not-a-number"
    with pytest.raises(MalformedSecCompanyFactsError, match="valid Decimal"):
        SecCompanyFactsNormalizer().extract(
            _company(document=invalid),
            _submissions(),
            normalized_at=NORMALIZED_AT,
        )


def test_duplicates_collapse_and_conflicting_values_fail() -> None:
    duplicate = _company_document()
    values = duplicate["facts"]["us-gaap"]["Assets"]["units"]["USD"]
    values.append(deepcopy(values[0]))
    result = SecCompanyFactsNormalizer().extract(
        _company(document=duplicate),
        _submissions(),
        normalized_at=NORMALIZED_AT,
    )
    assert result.facts_selected == 10
    assert result.skipped_counts["duplicate_identical"] == 1

    conflict = deepcopy(duplicate)
    conflict["facts"]["us-gaap"]["Assets"]["units"]["USD"][-1]["val"] = "5001"
    with pytest.raises(ConflictingSecFactError):
        SecCompanyFactsNormalizer().extract(
            _company(document=conflict),
            _submissions(),
            normalized_at=NORMALIZED_AT,
        )


def test_observation_uuid_is_snapshot_and_clock_independent_but_value_sensitive() -> None:
    submissions = _submissions()
    first_company = _company()
    second_company = _company(
        retrieved_at=RETRIEVED_AT + timedelta(days=1),
        checksum="b" * 64,
    )
    normalizer = SecCompanyFactsNormalizer()
    first_fact = normalizer.extract(
        first_company,
        submissions,
        normalized_at=NORMALIZED_AT,
    ).facts[0]
    second_fact = normalizer.extract(
        second_company,
        submissions,
        normalized_at=NORMALIZED_AT + timedelta(days=1),
    ).facts[0]
    first = sec_fact_to_observation(
        first_fact,
        first_company,
        submissions,
        normalized_at=NORMALIZED_AT,
    )
    second = sec_fact_to_observation(
        second_fact,
        second_company,
        submissions,
        normalized_at=NORMALIZED_AT + timedelta(days=1),
    )

    assert first.observation_id == second.observation_id
    assert first.raw_record_id != second.raw_record_id
    assert first.source.source_id == COMPANYFACTS_SOURCE_ID
    assert str(first_company.record_id) in first.source.record_key
    assert str(submissions.record_id) in first.source.record_key
    assert first.period_end.tzinfo is UTC
    assert first.frequency in {DataFrequency.ANNUAL, DataFrequency.QUARTERLY}

    research_company = _company(document=_company_document_with_research_facts())
    research_facts = normalizer.extract(
        research_company,
        submissions,
        normalized_at=NORMALIZED_AT,
    ).facts
    diluted_eps = next(
        fact
        for fact in research_facts
        if fact.field_name == "fundamental.diluted_earnings_per_share"
        and fact.frequency is DataFrequency.ANNUAL
    )
    diluted_eps_observation = sec_fact_to_observation(
        diluted_eps,
        research_company,
        submissions,
        normalized_at=NORMALIZED_AT,
    )
    assert diluted_eps_observation.unit == "USD/shares"

    annual_revenue = next(
        fact
        for fact in normalizer.extract(
            first_company,
            submissions,
            normalized_at=NORMALIZED_AT,
        ).facts
        if fact.field_name == "fundamental.revenue" and fact.frequency is DataFrequency.ANNUAL
    )
    stable_revenue = sec_fact_to_observation(
        annual_revenue,
        first_company,
        submissions,
        normalized_at=NORMALIZED_AT,
    )
    assert str(stable_revenue.observation_id) == "1854295b-134d-52f3-944e-c3e12cde9c77"

    revised_document = _company_document()
    revised_document["facts"]["us-gaap"]["Assets"]["units"]["USD"][0]["val"] = "5001"
    revised_company = _company(document=revised_document)
    revised_fact = next(
        fact
        for fact in normalizer.extract(
            revised_company,
            submissions,
            normalized_at=NORMALIZED_AT,
        ).facts
        if fact.field_name == "fundamental.assets" and fact.frequency is DataFrequency.ANNUAL
    )
    original_fact = next(
        fact
        for fact in normalizer.extract(
            first_company,
            submissions,
            normalized_at=NORMALIZED_AT,
        ).facts
        if fact.field_name == "fundamental.assets" and fact.frequency is DataFrequency.ANNUAL
    )
    original = sec_fact_to_observation(
        original_fact,
        first_company,
        submissions,
        normalized_at=NORMALIZED_AT,
    )
    revised = sec_fact_to_observation(
        revised_fact,
        revised_company,
        submissions,
        normalized_at=NORMALIZED_AT,
    )
    assert original.observation_id != revised.observation_id


def test_sec_revenue_context_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two annual filings and two quarterly filings across one generic US GAAP issuer.
    accn_native_only = "0000002488-25-000001"
    accn_revenues_only = "0000002488-24-000001"
    accn_sales_only = "0000002488-25-000002"
    accn_both_aliases_equal = "0000002488-24-000002"
    accn_native_and_diff_alias = "0000002488-25-000003"
    amd_config = SecAssetConfiguration(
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
    submissions_doc = {
        "cik": amd_config.cik,
        "name": amd_config.name,
        "tickers": ["AMD"],
        "exchanges": ["NASDAQ"],
        "filings": {
            "recent": {
                "accessionNumber": [
                    accn_native_only,
                    accn_revenues_only,
                    accn_sales_only,
                    accn_both_aliases_equal,
                    accn_native_and_diff_alias,
                ],
                "filingDate": [
                    "2026-01-30",
                    "2025-01-30",
                    "2025-11-01",
                    "2025-04-30",
                    "2026-04-30",
                ],
                "reportDate": [
                    "2025-12-31",
                    "2024-12-31",
                    "2025-09-30",
                    "2025-03-31",
                    "2026-03-31",
                ],
                "acceptanceDateTime": [
                    "2026-01-30T21:00:00Z",
                    "2025-01-30T21:00:00Z",
                    "2025-11-01T21:00:00Z",
                    "2025-04-30T21:00:00Z",
                    "2026-04-30T21:00:00Z",
                ],
                "form": ["10-K", "10-K", "10-Q", "10-Q", "10-Q"],
                "primaryDocument": [f"amd-{i}.htm" for i in range(5)],
            },
            "files": [],
        },
    }

    def fact(
        *,
        accn: str,
        start: str,
        end: str,
        form: str,
        fp: str,
        fy: str,
        filed: str,
        val: str,
    ) -> dict[str, object]:
        return {
            "accn": accn,
            "start": start,
            "end": end,
            "form": form,
            "fp": fp,
            "fy": fy,
            "filed": filed,
            "val": val,
        }

    submissions = _record(
        source_id=amd_config.submissions_source_id,
        schema_version=SUBMISSIONS_SCHEMA_VERSION,
        document_type="submissions",
        document=submissions_doc,
        asset_id=amd_config.asset_id,
        cik=amd_config.cik,
        entity_name=amd_config.name,
    )
    companyfacts_doc = {
        "cik": amd_config.cik,
        "entityName": amd_config.name,
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [
                            fact(
                                accn=accn_native_only,
                                start="2025-01-01",
                                end="2025-12-31",
                                form="10-K",
                                fp="FY",
                                fy="2025",
                                filed="2026-01-30",
                                val="1000",
                            ),
                            fact(
                                accn=accn_native_and_diff_alias,
                                start="2026-01-01",
                                end="2026-03-31",
                                form="10-Q",
                                fp="Q1",
                                fy="2026",
                                filed="2026-04-30",
                                val="300",
                            ),
                        ]
                    }
                },
                "Revenues": {
                    "units": {
                        "USD": [
                            # Equal to native -> skipped as revenue_alias_matches_native
                            fact(
                                accn=accn_native_only,
                                start="2025-01-01",
                                end="2025-12-31",
                                form="10-K",
                                fp="FY",
                                fy="2025",
                                filed="2026-01-30",
                                val="1000",
                            ),
                            # Native absent -> selected
                            fact(
                                accn=accn_revenues_only,
                                start="2024-01-01",
                                end="2024-12-31",
                                form="10-K",
                                fp="FY",
                                fy="2024",
                                filed="2025-01-30",
                                val="850",
                            ),
                            # Native absent, both equal aliases -> Revenues preferred
                            fact(
                                accn=accn_both_aliases_equal,
                                start="2025-01-01",
                                end="2025-03-31",
                                form="10-Q",
                                fp="Q1",
                                fy="2025",
                                filed="2025-04-30",
                                val="210",
                            ),
                            # Divergent from native (CVX pattern) -> native preserved, alias skipped
                            fact(
                                accn=accn_native_and_diff_alias,
                                start="2026-01-01",
                                end="2026-03-31",
                                form="10-Q",
                                fp="Q1",
                                fy="2026",
                                filed="2026-04-30",
                                val="325",
                            ),
                            # Out-of-contract YTD (>110d Q1) and wrong currency ignored cleanly
                            fact(
                                accn=accn_native_and_diff_alias,
                                start="2025-10-01",
                                end="2026-03-31",
                                form="10-Q",
                                fp="Q1",
                                fy="2026",
                                filed="2026-04-30",
                                val="999",
                            ),
                        ],
                        "EUR": [
                            fact(
                                accn=accn_revenues_only,
                                start="2024-01-01",
                                end="2024-12-31",
                                form="10-K",
                                fp="FY",
                                fy="2024",
                                filed="2025-01-30",
                                val="777",
                            )
                        ],
                    }
                },
                "SalesRevenueNet": {
                    "units": {
                        "USD": [
                            fact(
                                accn=accn_sales_only,
                                start="2025-07-01",
                                end="2025-09-30",
                                form="10-Q",
                                fp="Q3",
                                fy="2025",
                                filed="2025-11-01",
                                val="225",
                            ),
                            # Equal duplicate to Revenues -> Revenues kept, duplicate skipped
                            fact(
                                accn=accn_both_aliases_equal,
                                start="2025-01-01",
                                end="2025-03-31",
                                form="10-Q",
                                fp="Q1",
                                fy="2025",
                                filed="2025-04-30",
                                val="210",
                            ),
                        ]
                    }
                },
            }
        },
    }
    companyfacts = _record(
        source_id=amd_config.companyfacts_source_id,
        schema_version=COMPANYFACTS_SCHEMA_VERSION,
        document_type="company_facts",
        document=companyfacts_doc,
        asset_id=amd_config.asset_id,
        cik=amd_config.cik,
        entity_name=amd_config.name,
    )

    normalizer = SecCompanyFactsNormalizer(amd_config)
    result = normalizer.extract(companyfacts, submissions, normalized_at=NORMALIZED_AT)

    selected = {
        fact_item.accession_number: (fact_item.tag, fact_item.value)
        for fact_item in result.facts
        if fact_item.field_name == "fundamental.revenue"
    }
    assert selected == {
        accn_revenues_only: ("Revenues", Decimal("850")),
        accn_both_aliases_equal: ("Revenues", Decimal("210")),
        accn_sales_only: ("SalesRevenueNet", Decimal("225")),
        accn_native_only: (
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            Decimal("1000"),
        ),
        accn_native_and_diff_alias: (
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            Decimal("300"),
        ),
    }
    assert result.field_counts["fundamental.revenue"] == 5
    assert result.skipped_counts["revenue_alias_matches_native"] == 1
    assert result.skipped_counts["conflicting_native_revenue:Revenues"] == 1
    assert result.skipped_counts["revenue_alias_equivalent_duplicate"] == 1
    assert result.skipped_counts["non_discrete_quarter_duration"] == 1

    # Alias observations use REVENUE_ALIAS_TRANSFORMATION_VERSION while native stays unchanged.
    versions = {
        fact_item.accession_number: sec_fact_to_observation(
            fact_item,
            companyfacts,
            submissions,
            normalized_at=NORMALIZED_AT,
            configuration=amd_config,
        )
        for fact_item in result.facts
    }
    assert (
        versions[accn_revenues_only].transformation_version == REVENUE_ALIAS_TRANSFORMATION_VERSION
    )
    assert versions[accn_sales_only].transformation_version == REVENUE_ALIAS_TRANSFORMATION_VERSION
    sales_key = json.loads(versions[accn_sales_only].source.record_key or "{}")
    assert sales_key["tag"] == "SalesRevenueNet"
    assert versions[accn_native_only].transformation_version == sec_transformation_version(
        amd_config
    )

    # Conflicting competing aliases without native fail fast.
    conflict_doc = deepcopy(companyfacts_doc)
    conflict_doc["facts"]["us-gaap"]["SalesRevenueNet"]["units"]["USD"].append(
        fact(
            accn=accn_revenues_only,
            start="2024-01-01",
            end="2024-12-31",
            form="10-K",
            fp="FY",
            fy="2024",
            filed="2025-01-30",
            val="851",
        )
    )
    conflict_cf = _record(
        source_id=amd_config.companyfacts_source_id,
        schema_version=COMPANYFACTS_SCHEMA_VERSION,
        document_type="company_facts",
        document=conflict_doc,
        asset_id=amd_config.asset_id,
        cik=amd_config.cik,
        entity_name=amd_config.name,
    )
    with pytest.raises(ConflictingSecFactError, match="revenue alias context"):
        normalizer.extract(conflict_cf, submissions, normalized_at=NORMALIZED_AT)

    # IFRS issuers ignore us-gaap aliases even if us-gaap concepts appear alongside ifrs-full.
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
    ifrs_sub = _record(
        source_id=ifrs_config.submissions_source_id,
        schema_version=SUBMISSIONS_SCHEMA_VERSION,
        document_type="submissions",
        document={
            "cik": ifrs_config.cik,
            "name": ifrs_config.name,
            "tickers": ["TSM"],
            "exchanges": ["NYSE"],
            "filings": {
                "recent": {
                    "accessionNumber": ["0001046179-26-000001"],
                    "filingDate": ["2026-02-20"],
                    "reportDate": ["2025-12-31"],
                    "acceptanceDateTime": ["2026-02-20T21:00:00Z"],
                    "form": ["20-F"],
                    "primaryDocument": ["tsm-20f.htm"],
                },
                "files": [],
            },
        },
        asset_id=ifrs_config.asset_id,
        cik=ifrs_config.cik,
        entity_name=ifrs_config.name,
    )
    ifrs_cf = _record(
        source_id=ifrs_config.companyfacts_source_id,
        schema_version=COMPANYFACTS_SCHEMA_VERSION,
        document_type="company_facts",
        document={
            "cik": ifrs_config.cik,
            "entityName": ifrs_config.name,
            "facts": {
                "ifrs-full": {},
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [
                                fact(
                                    accn="0001046179-26-000001",
                                    start="2025-01-01",
                                    end="2025-12-31",
                                    form="20-F",
                                    fp="FY",
                                    fy="2025",
                                    filed="2026-02-20",
                                    val="999",
                                )
                            ]
                        }
                    }
                },
            },
        },
        asset_id=ifrs_config.asset_id,
        cik=ifrs_config.cik,
        entity_name=ifrs_config.name,
    )
    ifrs_result = SecCompanyFactsNormalizer(ifrs_config).extract(
        ifrs_cf, ifrs_sub, normalized_at=NORMALIZED_AT
    )
    assert ifrs_result.facts == ()


def test_sec_validation_cost_and_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    companyfacts = _company()
    submissions = _submissions()
    normalizer = SecCompanyFactsNormalizer()

    counts = {"cf_validate": 0, "index_build": 0}
    orig_cf_validate = normalizer_module._validate_companyfacts_record
    orig_index_build = SecFilingIndex.from_raw_record

    def counted_cf_validate(*args: object, **kwargs: object) -> object:
        counts["cf_validate"] += 1
        return orig_cf_validate(*args, **kwargs)  # type: ignore[arg-type]

    def counted_index_build(*args: object, **kwargs: object) -> SecFilingIndex:
        counts["index_build"] += 1
        return orig_index_build(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(normalizer_module, "_validate_companyfacts_record", counted_cf_validate)
    monkeypatch.setattr(SecFilingIndex, "from_raw_record", counted_index_build)

    pair = validate_sec_snapshot_pair(companyfacts, submissions)
    extraction = normalizer.extract_from_validated_pair(
        companyfacts,
        submissions,
        normalized_at=NORMALIZED_AT,
        validated_pair=pair,
    )
    assert len(extraction.facts) == 10
    observations_from_pair = [
        sec_fact_to_observation_from_pair(
            item,
            companyfacts,
            submissions,
            normalized_at=NORMALIZED_AT,
            validated_pair=pair,
        )
        for item in extraction.facts
    ]
    assert counts == {"cf_validate": 1, "index_build": 1}

    # Exact parity against standalone API, which validates once per standalone call.
    observations_standalone = [
        sec_fact_to_observation(
            item,
            companyfacts,
            submissions,
            normalized_at=NORMALIZED_AT,
        )
        for item in extraction.facts
    ]
    assert observations_from_pair == observations_standalone
    assert counts == {"cf_validate": 1 + 10, "index_build": 1 + 10}

    # Mismatched pair metadata fails closed.
    other_cf = _company()
    with pytest.raises(SecCompanyFactsNormalizationError, match="Company Facts RawRecord"):
        normalizer.extract_from_validated_pair(
            other_cf,
            submissions,
            normalized_at=NORMALIZED_AT,
            validated_pair=pair,
        )
